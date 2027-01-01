import { useContext, useState } from 'react';
import { SortableTh } from './SortableTh';
import { fmtPct, moneyIn } from '../utils/format';
import { BookCurrency, useBookMoney } from '../utils/moneyContext';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export interface RetroAppliedContract {
  programmeId: string;
  programmeName: string;
  structure: string;
  status: string;
  signedLine: number;
  limit: number;
  attachment: number;
  depositPremium: number;
  rol: number;
}

export interface RetroApplyResponse {
  createdContracts: RetroAppliedContract[];
  count: number;
  status: string;
}

export interface RetroHedgeIdea {
  structure: 'AGGREGATE' | 'OCCURRENCE';
  limitM: number;
  attachmentM: number;
  lolPct: number;
  rolPct: number;
  premiumM: number;
  expectedRecoveryM: number;
  expectedProfitM: number;
  tvar250ReliefM: number;
  verdict: 'WORTH_TRYING' | 'TAIL_HEDGE';
}

export interface RetroInForceHedge {
  programmeId: string;
  name: string;
  structure: string;
  status: string;
  linePct: number;
  premiumM: number;
  expectedRecoveryM: number;
}

export interface RetroRiskSummary {
  expectedLossM: number;
  var100M: number;
  tvar250M: number;
}

export interface RetroPackageLayer {
  structure: 'AGGREGATE' | 'OCCURRENCE' | 'PROPORTIONAL' | 'ILW';
  stackPosition: number;
  addedStep: number;
  attachmentM: number;
  limitM: number;
  exhaustM: number;
  linePct: number;
  lineLimitM: number;
  lolPct: number;
  rolPct: number;
  premiumM: number;
  expectedRecoveryM: number;
  netCostM: number;
  tvar250ReliefM: number;
  attachProbabilityPct: number;
  exhaustProbabilityPct: number;
  reinstatements?: number | null;
  reinstatementPct?: number | null;
}

export interface RetroHedgePackage {
  layers: RetroPackageLayer[];
  premiumM: number;
  expectedRecoveryM: number;
  netCostM: number;
  lineLimitM: number;
  gross: RetroRiskSummary;
  current: RetroRiskSummary;
  after: RetroRiskSummary;
  tvar250ReliefM: number;
  var100ReliefM: number;
  considered: number;
  costOfCapitalPct: number;
  notes: string[];
  tower?: boolean;
  minBoughtLinePct?: number;
  retroEngineRev?: number | null;
}

export interface RetroHedgeIdeasResponse {
  asOfDate: string | null;
  programmeCount: number;
  subjectExpectedLossM: number;
  subjectTvar250M: number;
  considered: number;
  inForceHedges?: RetroInForceHedge[];
  inForcePremiumM?: number;
  inForceExpectedRecoveryM?: number;
  package?: RetroHedgePackage | null;
  ideas: RetroHedgeIdea[];
}

const retroKind = (structure: string) => (structure === 'AGGREGATE' ? 'Agg XL' : 'Cat XL');

function catReinstatementLabel(count: number, pct: number): string {
  const noun = count === 1 ? 'reinstatement' : 'reinstatements';
  return `${count} ${noun} at ${pct}%`;
}

const RISK_ROWS: { key: keyof RetroRiskSummary; label: string }[] = [
  { key: 'expectedLossM', label: 'Expected loss' },
  { key: 'var100M', label: '1-in-100 loss' },
  { key: 'tvar250M', label: '1-in-250 TVaR' },
];

function InForceHedgeTable({ hedges, style }: { hedges: RetroInForceHedge[]; style?: React.CSSProperties }) {
  const { fmtMoneyM } = useBookMoney();
  const [sort, setSort] = useState<TableSort | null>(null);
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));
  const rows = sortBy(hedges, sort, (h, column) => {
    switch (column) {
      case 'hedge':
        return h.name;
      case 'type':
        return h.structure.replace('_', ' ');
      case 'line':
        return h.linePct;
      case 'premium':
        return h.premiumM;
      case 'recovery':
        return h.expectedRecoveryM;
      default:
        return null;
    }
  });
  return (
    <div className="table-wrap" style={style}>
      <table className="compact-table" aria-label="In-force hedges">
        <thead>
          <tr>
            <SortableTh column="hedge" sort={sort} onSort={onSort}>Hedge</SortableTh>
            <SortableTh column="type" sort={sort} onSort={onSort}>Type</SortableTh>
            <SortableTh column="line" sort={sort} onSort={onSort} className="num">Line</SortableTh>
            <SortableTh column="premium" sort={sort} onSort={onSort} className="num">Premium</SortableTh>
            <SortableTh column="recovery" sort={sort} onSort={onSort} className="num">Expected recovery</SortableTh>
          </tr>
        </thead>
        <tbody>
          {rows.map((h) => (
            <tr key={h.programmeId}>
              <td>{h.name}</td>
              <td>{h.structure.replace('_', ' ')}</td>
              <td className="num">{fmtPct(h.linePct, 0)}</td>
              <td className="num">{fmtMoneyM(h.premiumM, 2)}</td>
              <td className="num">{fmtMoneyM(h.expectedRecoveryM, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ImpactTable({ pkg, hasInForce }: { pkg: RetroHedgePackage; hasInForce: boolean }) {
  const { fmtMoneyM } = useBookMoney();
  const [sort, setSort] = useState<TableSort | null>(null);
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));
  const rows = sortBy(RISK_ROWS, sort, ({ key, label }, column) => {
    switch (column) {
      case 'book':
        return label;
      case 'gross':
        return pkg.gross[key];
      case 'current':
        return pkg.current[key];
      case 'after':
        return pkg.after[key];
      case 'change':
        return pkg.after[key] - pkg.current[key];
      default:
        return null;
    }
  });
  return (
    <div className="table-wrap">
      <table className="compact-table" aria-label="Retro purchase impact">
        <thead>
          <tr>
            <SortableTh column="book" sort={sort} onSort={onSort}>UNL book</SortableTh>
            <SortableTh column="gross" sort={sort} onSort={onSort} className="num">Gross</SortableTh>
            {hasInForce && <SortableTh column="current" sort={sort} onSort={onSort} className="num">After in-force hedges</SortableTh>}
            <SortableTh column="after" sort={sort} onSort={onSort} className="num">After this purchase</SortableTh>
            <SortableTh column="change" sort={sort} onSort={onSort} className="num">Change</SortableTh>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ key, label }) => (
            <tr key={key}>
              <td>{label}</td>
              <td className="num">{fmtMoneyM(pkg.gross[key], 1)}</td>
              {hasInForce && <td className="num">{fmtMoneyM(pkg.current[key], 1)}</td>}
              <td className="num">{fmtMoneyM(pkg.after[key], 1)}</td>
              <td className="num">{fmtMoneyM(pkg.after[key] - pkg.current[key], 1, { signed: true })}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function layerPlacement(layers: RetroPackageLayer[], index: number, currency?: string): string {
  const { fmtMoneyM } = moneyIn(currency);
  const layer = layers[index];
  // The stack sits above the cover that reaches furthest, not the first one this attachment enters.
  const overlapped = layers.slice(0, index).reduce<RetroPackageLayer | null>((highest, prev) => {
    if (prev.structure !== layer.structure || layer.attachmentM >= prev.exhaustM - 0.05) return highest;
    if (highest == null || prev.exhaustM > highest.exhaustM) return prev;
    return highest;
  }, null);
  if (overlapped) {
    return `Overlaps the ${retroKind(overlapped.structure)} ${fmtMoneyM(overlapped.limitM, 0)} xs ${fmtMoneyM(overlapped.attachmentM, 1)} below. A stack attaches at ${fmtMoneyM(overlapped.exhaustM, 1)}.`;
  }
  const kind = retroKind(layer.structure);
  if (layer.stackPosition === 1) {
    return `Bottom of the ${kind} tower, exhausts at ${fmtMoneyM(layer.exhaustM, 1)}; added at step ${layer.addedStep}`;
  }
  return `Layer ${layer.stackPosition} of the ${kind} tower, attaches at ${fmtMoneyM(layer.attachmentM, 1)} and exhausts at ${fmtMoneyM(layer.exhaustM, 1)}; added at step ${layer.addedStep}`;
}

function LayerStack({ layers }: { layers: RetroPackageLayer[] }) {
  const currency = useContext(BookCurrency);
  const { fmtMoneyM } = useBookMoney();
  const [sort, setSort] = useState<TableSort | null>(null);
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));
  const rows = sortBy(
    layers.map((layer, index) => ({ layer, index })),
    sort,
    ({ layer: l }, column) => {
      switch (column) {
        case 'layer':
          return `${retroKind(l.structure)} ${l.limitM} xs ${l.attachmentM}`;
        case 'line':
          return l.linePct;
        case 'limit':
          return l.lineLimitM;
        case 'rol':
          return l.rolPct;
        case 'premium':
          return l.premiumM;
        case 'recovery':
          return l.expectedRecoveryM;
        case 'cost':
          return l.netCostM;
        case 'relief':
          return l.tvar250ReliefM;
        case 'attach':
          return l.attachProbabilityPct;
        default:
          return null;
      }
    },
  );
  return (
    <div className="table-wrap">
      <table className="compact-table" aria-label="Retro layer stack">
        <thead>
          <tr>
            <SortableTh column="layer" sort={sort} onSort={onSort}>Layer</SortableTh>
            <SortableTh column="line" sort={sort} onSort={onSort} className="num">Line</SortableTh>
            <SortableTh column="limit" sort={sort} onSort={onSort} className="num">Limit bought</SortableTh>
            <SortableTh column="rol" sort={sort} onSort={onSort} className="num">ROL</SortableTh>
            <SortableTh column="premium" sort={sort} onSort={onSort} className="num">Premium</SortableTh>
            <SortableTh column="recovery" sort={sort} onSort={onSort} className="num">Expected recovery</SortableTh>
            <SortableTh column="cost" sort={sort} onSort={onSort} className="num">Net cost</SortableTh>
            <SortableTh column="relief" sort={sort} onSort={onSort} className="num">1-in-250 relief</SortableTh>
            <SortableTh column="attach" sort={sort} onSort={onSort} className="num">Attach / exhaust</SortableTh>
          </tr>
        </thead>
        <tbody>
          {rows.map(({ layer: l, index }) => (
            <tr key={`${l.structure}-${l.attachmentM}-${l.limitM}`}>
              <td>
                {retroKind(l.structure)} {fmtMoneyM(l.limitM, 0)} xs {fmtMoneyM(l.attachmentM, 1)}
                <div className="deal-sub">{layerPlacement(layers, index, currency)}</div>
                {l.structure === 'OCCURRENCE' && l.reinstatements != null && (
                  <div className="deal-sub">{catReinstatementLabel(l.reinstatements, l.reinstatementPct ?? 100)}</div>
                )}
              </td>
              <td className="num">{fmtPct(l.linePct, 0)}</td>
              <td className="num">{fmtMoneyM(l.lineLimitM, 1)}</td>
              <td className="num">
                {fmtPct(l.rolPct, 1)}
                <div className="deal-sub">LOL {fmtPct(l.lolPct, 1)}</div>
              </td>
              <td className="num">{fmtMoneyM(l.premiumM, 2)}</td>
              <td className="num">{fmtMoneyM(l.expectedRecoveryM, 2)}</td>
              <td className="num">{fmtMoneyM(l.netCostM, 2)}</td>
              <td className="num">{fmtMoneyM(l.tvar250ReliefM, 1)}</td>
              <td className="num">
                {fmtPct(l.attachProbabilityPct, 1)} / {fmtPct(l.exhaustProbabilityPct, 1)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function RetroPackageSummary({ data }: { data: RetroHedgeIdeasResponse }) {
  const { fmtMoneyM } = useBookMoney();
  const pkg = data.package ?? null;
  const inForce = data.inForceHedges ?? [];
  const hasInForce = inForce.length > 0;
  const [ideaSort, setIdeaSort] = useState<TableSort | null>(null);
  const onIdeaSort = (column: string) => setIdeaSort((current) => toggleSort(current, column));
  const ideas = sortBy(data.ideas, ideaSort, (idea, column) => {
    switch (column) {
      case 'idea':
        return `${retroKind(idea.structure)} ${idea.limitM} xs ${idea.attachmentM}`;
      case 'premium':
        return idea.premiumM;
      case 'recovery':
        return idea.expectedRecoveryM;
      case 'profit':
        return idea.expectedProfitM;
      case 'relief':
        return idea.tvar250ReliefM;
      case 'read':
        return idea.verdict === 'WORTH_TRYING' ? 'Worth trying' : 'Tail hedge';
      default:
        return null;
    }
  });
  return (
    <div style={{ marginTop: 10, display: 'grid', gap: 12 }} data-testid="retro-hedge-ideas">
      <div className="deal-sub">
        UNL book{data.asOfDate ? ` at ${data.asOfDate}` : ''}: {data.programmeCount} programmes. This is sized on the
        book as it stands, not on a frontier point. Re-run it after you change the assumed lines.
      </div>

      <section data-testid="retro-in-force">
        <h4 style={{ margin: '0 0 4px' }}>Already in force</h4>
        {hasInForce ? (
          <>
            <div className="deal-sub" style={{ marginBottom: 4 }}>
              {inForce.length} hedge{inForce.length === 1 ? '' : 's'} costing {fmtMoneyM(data.inForcePremiumM ?? 0, 2)} with{' '}
              {fmtMoneyM(data.inForceExpectedRecoveryM ?? 0, 2)} expected recovery. They recover first, so the suggestion
              below is sized on what they leave.
            </div>
            <InForceHedgeTable hedges={inForce} />
          </>
        ) : (
          <div className="deal-sub">No in-force hedges are counted.</div>
        )}
      </section>

      {pkg && (
        <section data-testid="retro-package">
          <h4 style={{ margin: '0 0 4px' }}>Suggested retro purchase</h4>
          {pkg.layers.length === 0 ? (
            <div className="deal-sub">Nothing to buy on these curves and limits.</div>
          ) : (
            <>
              <div
                style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12, marginBottom: 6 }}
                data-testid="retro-package-totals"
              >
                <span>
                  Premium spend <b>{fmtMoneyM(pkg.premiumM, 2)}</b>
                </span>
                <span>
                  Limit bought <b>{fmtMoneyM(pkg.lineLimitM, 1)}</b> across {pkg.layers.length} layer
                  {pkg.layers.length === 1 ? '' : 's'}
                </span>
                <span>
                  Expected recovery <b>{fmtMoneyM(pkg.expectedRecoveryM, 2)}</b>
                </span>
                <span>
                  Net cost <b>{fmtMoneyM(pkg.netCostM, 2)}</b>
                </span>
                <span>
                  1-in-250 relief <b>{fmtMoneyM(pkg.tvar250ReliefM, 1)}</b>
                </span>
              </div>
              <div className="deal-sub" style={{ marginBottom: 6 }}>
                Buy these together. Layers of one type stack without overlapping, and Cat XL recoveries come off the
                annual loss before Agg XL responds. A layer was added only when its net cost was below{' '}
                {fmtPct(pkg.costOfCapitalPct, 0)} of the 1-in-250 capital it frees.
              </div>
              <LayerStack layers={pkg.layers} />
            </>
          )}
          <div style={{ marginTop: 8 }}>
            <ImpactTable pkg={pkg} hasInForce={hasInForce} />
          </div>
          {pkg.notes.map((note) => (
            <div key={note} className="deal-sub" style={{ marginTop: 4 }}>
              {note}
            </div>
          ))}
        </section>
      )}

      <details>
        <summary style={{ fontSize: 12, cursor: 'pointer' }}>
          Single-cover ideas ({data.ideas.length} of {data.considered} considered)
        </summary>
        <div className="deal-sub" style={{ margin: '4px 0' }}>
          Each one is scored on its own against the same book. They overlap each other and the suggestion above, so do
          not add them up.
        </div>
        {data.ideas.length === 0 ? (
          <div className="deal-sub">Nothing on these curves is worth trying against this UNL book.</div>
        ) : (
          <div className="table-wrap">
            <table className="compact-table">
              <thead>
                <tr>
                  <SortableTh column="idea" sort={ideaSort} onSort={onIdeaSort}>Idea</SortableTh>
                  <SortableTh column="premium" sort={ideaSort} onSort={onIdeaSort} className="num">Premium</SortableTh>
                  <SortableTh column="recovery" sort={ideaSort} onSort={onIdeaSort} className="num">Recovery</SortableTh>
                  <SortableTh column="profit" sort={ideaSort} onSort={onIdeaSort} className="num">Profit</SortableTh>
                  <SortableTh column="relief" sort={ideaSort} onSort={onIdeaSort} className="num">1-in-250 relief</SortableTh>
                  <SortableTh column="read" sort={ideaSort} onSort={onIdeaSort}>Read</SortableTh>
                </tr>
              </thead>
              <tbody>
                {ideas.map((idea) => (
                  <tr key={`${idea.structure}-${idea.limitM}-${idea.attachmentM}`}>
                    <td>
                      {retroKind(idea.structure)} {fmtMoneyM(idea.limitM, 0)} xs {fmtMoneyM(idea.attachmentM, 0)}
                      <div className="deal-sub">
                        ROL {fmtPct(idea.rolPct, 1)} at LOL {fmtPct(idea.lolPct, 1)}
                      </div>
                    </td>
                    <td className="num">{fmtMoneyM(idea.premiumM, 2)}</td>
                    <td className="num">{fmtMoneyM(idea.expectedRecoveryM, 2)}</td>
                    <td className="num">{fmtMoneyM(idea.expectedProfitM, 2)}</td>
                    <td className="num">{fmtMoneyM(idea.tvar250ReliefM, 2)}</td>
                    <td>{idea.verdict === 'WORTH_TRYING' ? 'Worth trying' : 'Tail hedge'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </details>
    </div>
  );
}

export function FrontierRetroStackPanel({
  pointIndex,
  pkg,
  inForceHedges,
  applying,
  applyError,
  appliedResult,
  onConfirmApply,
  onResimulate,
}: {
  pointIndex: number;
  pkg: RetroHedgePackage;
  inForceHedges: RetroInForceHedge[];
  applying: boolean;
  applyError: string | null;
  appliedResult: RetroApplyResponse | null;
  onConfirmApply: (layers: RetroPackageLayer[], status: 'QUOTED' | 'BOUND') => Promise<void> | void;
  onResimulate: () => void;
}) {
  const { fmtMoneyM } = useBookMoney();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [targetStatus, setTargetStatus] = useState<'QUOTED' | 'BOUND'>('QUOTED');
  const [confirmSort, setConfirmSort] = useState<TableSort | null>(null);
  const onConfirmSort = (column: string) => setConfirmSort((current) => toggleSort(current, column));
  const confirmLayers = sortBy(pkg.layers, confirmSort, (l, column) => {
    switch (column) {
      case 'contract':
        return `${retroKind(l.structure)} ${l.limitM} xs ${l.attachmentM}`;
      case 'line':
        return l.linePct;
      case 'rol':
        return l.rolPct;
      case 'premium':
        return l.premiumM;
      case 'recovery':
        return l.expectedRecoveryM;
      default:
        return null;
    }
  });
  const hasInForce = inForceHedges.length > 0;
  const inForcePrem = inForceHedges.reduce((acc, h) => acc + h.premiumM, 0);
  const inForceRec = inForceHedges.reduce((acc, h) => acc + h.expectedRecoveryM, 0);

  const handleConfirm = async () => {
    await onConfirmApply(pkg.layers, targetStatus);
    setConfirmOpen(false);
  };

  return (
    <div className="panel" style={{ marginBottom: 14 }} data-testid="frontier-retro-stack">
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          marginBottom: 8,
        }}
      >
        <div>
          <h3 style={{ margin: 0, fontSize: 13, fontWeight: 600, color: 'var(--accent-soft)' }}>
            Joint Retro Hedge Stack — Point #{pointIndex + 1}
          </h3>
          <div className="deal-sub" style={{ marginTop: 2 }}>
            Optimized jointly with the inwards book on this frontier point. Scrubbing points updates both inwards lines and the outwards buy.
          </div>
          {pkg.retroEngineRev == null && pkg.minBoughtLinePct != null && (
            <div className="deal-sub" data-testid="frontier-retro-rules">
              This stack came from an older optimizer worker. It ignored the tower and the minimum line, so these layers can overlap and a bought cover can be any share.
            </div>
          )}
          {pkg.retroEngineRev != null && pkg.minBoughtLinePct != null && (
            <div className="deal-sub" data-testid="frontier-retro-rules">
              {pkg.tower
                ? 'Tower is on. The next layer attaches where the one below exhausts.'
                : 'Tower is off. Covers on one band can both be bought when their lines add to at most 100%.'}{' '}
              {pkg.minBoughtLinePct > 0
                ? `A bought cover is at least ${pkg.minBoughtLinePct}% of the layer, or it is not bought.`
                : 'A bought cover can be any share of the layer.'}
            </div>
          )}
        </div>
        {pkg.layers.length > 0 && (
          <button
            type="button"
            className="btn"
            style={{ background: 'var(--teal-strong)', height: 30, fontSize: 12 }}
            data-testid="open-retro-apply-btn"
            disabled={applying}
            onClick={() => setConfirmOpen(true)}
          >
            {applying ? 'Adding to book…' : `Add ${pkg.layers.length} Layer${pkg.layers.length === 1 ? '' : 's'} to Book…`}
          </button>
        )}
      </div>

      {applyError && (
        <div className="error-banner" style={{ marginBottom: 8 }} role="alert">
          {applyError}
        </div>
      )}

      {appliedResult && (
        <div
          data-testid="retro-apply-success"
          style={{
            display: 'flex',
            flexWrap: 'wrap',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 10,
            padding: '8px 12px',
            marginBottom: 10,
            borderRadius: 6,
            border: '1px solid var(--positive)',
            background: 'var(--surface-sunken)',
            fontSize: 12,
          }}
        >
          <div>
            Added <b>{appliedResult.count}</b> retro hedge contract{appliedResult.count === 1 ? '' : 's'} ({appliedResult.status}) to the book:{' '}
            {appliedResult.createdContracts.map((c) => `${c.programmeName} (${c.programmeId})`).join(', ')}.
          </div>
          <button
            type="button"
            className="btn"
            style={{ height: 28, fontSize: 12 }}
            data-testid="retro-apply-resimulate-btn"
            onClick={onResimulate}
          >
            Simulate Book Again
          </button>
        </div>
      )}

      {hasInForce && (
        <details style={{ marginBottom: 8 }} data-testid="frontier-in-force-hedges">
          <summary style={{ fontSize: 12, cursor: 'pointer', color: 'var(--text-muted)' }}>
            In-force hedges held in book ({inForceHedges.length} · {fmtMoneyM(inForcePrem, 2)} prem · {fmtMoneyM(inForceRec, 2)} exp. recovery)
          </summary>
          <InForceHedgeTable hedges={inForceHedges} style={{ marginTop: 6 }} />
        </details>
      )}

      {pkg.layers.length === 0 ? (
        <div className="deal-sub" data-testid="frontier-retro-empty">
          {pkg.notes[0] ?? 'No retro cover improved this frontier point within the configured curves and limits.'}
        </div>
      ) : (
        <>
          <div
            style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12, marginBottom: 8 }}
            data-testid="frontier-retro-totals"
          >
            <span>
              Retro premium <b>{fmtMoneyM(pkg.premiumM, 2)}</b>
            </span>
            <span>
              Limit bought <b>{fmtMoneyM(pkg.lineLimitM, 1)}</b> across {pkg.layers.length} layer
              {pkg.layers.length === 1 ? '' : 's'}
            </span>
            <span>
              Expected recovery <b>{fmtMoneyM(pkg.expectedRecoveryM, 2)}</b>
            </span>
            <span>
              Net cost <b>{fmtMoneyM(pkg.netCostM, 2)}</b>
            </span>
            <span>
              1-in-250 relief <b>{fmtMoneyM(pkg.tvar250ReliefM, 1)}</b>
            </span>
          </div>
          <LayerStack layers={pkg.layers} />
          <div style={{ marginTop: 8 }}>
            <ImpactTable pkg={pkg} hasInForce={hasInForce} />
          </div>
        </>
      )}

      {pkg.notes.length > 0 && pkg.layers.length > 0 && (
        <div style={{ marginTop: 6 }}>
          {pkg.notes.map((note) => (
            <div key={note} className="deal-sub">
              {note}
            </div>
          ))}
        </div>
      )}

      {confirmOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="retro-apply-dialog-title"
          data-testid="retro-apply-confirm-dialog"
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 1000,
            background: 'rgba(0, 0, 0, 0.55)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
        >
          <div
            className="card"
            style={{
              width: 'min(640px, 100%)',
              maxHeight: '85vh',
              overflowY: 'auto',
              padding: 18,
              border: '1px solid var(--border-strong)',
            }}
          >
            <h3 id="retro-apply-dialog-title" style={{ margin: '0 0 6px', fontSize: 15 }}>
              Add Suggested Retro Stack to Book
            </h3>
            <p className="deal-sub" style={{ margin: '0 0 12px', fontSize: 12 }}>
              This creates {pkg.layers.length} real UNL retro hedge contract{pkg.layers.length === 1 ? '' : 's'} wired to your portfolio snapshot. Nothing is added until you confirm below.
            </p>

            <div className="table-wrap" style={{ marginBottom: 12 }}>
              <table className="compact-table" aria-label="Retro contracts to create">
                <thead>
                  <tr>
                    <SortableTh column="contract" sort={confirmSort} onSort={onConfirmSort}>Contract</SortableTh>
                    <SortableTh column="line" sort={confirmSort} onSort={onConfirmSort} className="num">Line</SortableTh>
                    <SortableTh column="rol" sort={confirmSort} onSort={onConfirmSort} className="num">ROL</SortableTh>
                    <SortableTh column="premium" sort={confirmSort} onSort={onConfirmSort} className="num">Premium</SortableTh>
                    <SortableTh column="recovery" sort={confirmSort} onSort={onConfirmSort} className="num">Exp. Recovery</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {confirmLayers.map((l) => (
                    <tr key={`confirm-${l.structure}-${l.attachmentM}-${l.limitM}`}>
                      <td>
                        Retro {retroKind(l.structure)} {fmtMoneyM(l.limitM, 0)} xs {fmtMoneyM(l.attachmentM, 1)}
                        {l.structure === 'OCCURRENCE' && l.reinstatements != null && (
                          <div className="deal-sub">{catReinstatementLabel(l.reinstatements, l.reinstatementPct ?? 100)}</div>
                        )}
                      </td>
                      <td className="num">{fmtPct(l.linePct, 0)}</td>
                      <td className="num">{fmtPct(l.rolPct, 1)}</td>
                      <td className="num">{fmtMoneyM(l.premiumM, 2)}</td>
                      <td className="num">{fmtMoneyM(l.expectedRecoveryM, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            <fieldset
              style={{
                border: '1px solid var(--surface-3)',
                borderRadius: 6,
                padding: '8px 12px',
                margin: '0 0 14px',
              }}
            >
              <legend style={{ fontSize: 11, color: 'var(--text-muted)', padding: '0 4px' }}>
                Contract status on creation
              </legend>
              <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', fontSize: 12 }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="retro-apply-status"
                    value="QUOTED"
                    checked={targetStatus === 'QUOTED'}
                    onChange={() => setTargetStatus('QUOTED')}
                  />
                  Quoted (test in optimizer without binding live book)
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="retro-apply-status"
                    value="BOUND"
                    checked={targetStatus === 'BOUND'}
                    onChange={() => setTargetStatus('BOUND')}
                  />
                  Bound (in-force on live book &amp; portfolio rollup)
                </label>
              </div>
            </fieldset>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
              <button
                type="button"
                className="btn btn-ghost"
                data-testid="retro-apply-cancel-btn"
                disabled={applying}
                onClick={() => setConfirmOpen(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn"
                style={{ background: 'var(--teal-strong)' }}
                data-testid="retro-apply-confirm-btn"
                disabled={applying}
                onClick={handleConfirm}
              >
                {applying
                  ? 'Creating contracts…'
                  : `Confirm & Create ${pkg.layers.length} Hedge Contract${pkg.layers.length === 1 ? '' : 's'}`}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
