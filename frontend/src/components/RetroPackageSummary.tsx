import { fmtMoneyM, fmtPct } from '../utils/format';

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
  structure: 'AGGREGATE' | 'OCCURRENCE';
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

const RISK_ROWS: { key: keyof RetroRiskSummary; label: string }[] = [
  { key: 'expectedLossM', label: 'Expected loss' },
  { key: 'var100M', label: '1-in-100 loss' },
  { key: 'tvar250M', label: '1-in-250 TVaR' },
];

function ImpactTable({ pkg, hasInForce }: { pkg: RetroHedgePackage; hasInForce: boolean }) {
  return (
    <div className="table-wrap">
      <table className="compact-table" aria-label="Retro purchase impact">
        <thead>
          <tr>
            <th>UNL book</th>
            <th className="num">Gross</th>
            {hasInForce && <th className="num">After in-force hedges</th>}
            <th className="num">After this purchase</th>
            <th className="num">Change</th>
          </tr>
        </thead>
        <tbody>
          {RISK_ROWS.map(({ key, label }) => (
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

function LayerStack({ layers }: { layers: RetroPackageLayer[] }) {
  return (
    <div className="table-wrap">
      <table className="compact-table" aria-label="Retro layer stack">
        <thead>
          <tr>
            <th>Layer</th>
            <th className="num">Line</th>
            <th className="num">Limit bought</th>
            <th className="num">ROL</th>
            <th className="num">Premium</th>
            <th className="num">Expected recovery</th>
            <th className="num">Net cost</th>
            <th className="num">1-in-250 relief</th>
            <th className="num">Attach / exhaust</th>
          </tr>
        </thead>
        <tbody>
          {layers.map((l) => (
            <tr key={`${l.structure}-${l.attachmentM}-${l.limitM}`}>
              <td>
                {retroKind(l.structure)} {fmtMoneyM(l.limitM, 0)} xs {fmtMoneyM(l.attachmentM, 1)}
                <div className="deal-sub">
                  {l.stackPosition === 1 ? 'Bottom' : `Layer ${l.stackPosition}`} of the {retroKind(l.structure)} tower,
                  exhausts at {fmtMoneyM(l.exhaustM, 1)}; added at step {l.addedStep}
                </div>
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
  const pkg = data.package ?? null;
  const inForce = data.inForceHedges ?? [];
  const hasInForce = inForce.length > 0;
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
            <div className="table-wrap">
              <table className="compact-table" aria-label="In-force hedges">
                <thead>
                  <tr>
                    <th>Hedge</th>
                    <th>Type</th>
                    <th className="num">Line</th>
                    <th className="num">Premium</th>
                    <th className="num">Expected recovery</th>
                  </tr>
                </thead>
                <tbody>
                  {inForce.map((h) => (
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
                  <th>Idea</th>
                  <th className="num">Premium</th>
                  <th className="num">Recovery</th>
                  <th className="num">Profit</th>
                  <th className="num">1-in-250 relief</th>
                  <th>Read</th>
                </tr>
              </thead>
              <tbody>
                {data.ideas.map((idea) => (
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
