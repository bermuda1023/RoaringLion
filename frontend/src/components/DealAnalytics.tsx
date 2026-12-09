import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { EpPack, HorizonMarginal, MarginalCase, NodeEp, RetroCoverRow } from '../types/dealAnalytics';
import type { PortfolioEpSlice } from '../types/contracts';
import { fmtMoneyM, fmtNum, fmtPct } from '../utils/format';
import { buildAppPath } from '../utils/urlRouting';
import { PortfolioCompareEpChart, PortfolioEpChart, type EpDimension, type EpMetricKey, type MatchedEpView } from './PortfolioEpChart';

type RiskView = 'ADJUSTED' | 'UNADJUSTED';
type ShareBasis = 'full' | 'line';
type BookHorizon = 'current' | 'planned';
type Netting = 'gross' | 'net';
type TailBasis = 'AEP' | 'OEP';

function slicesFor(pack: EpPack, dimension: EpDimension): PortfolioEpSlice[] {
  if (dimension === 'REGION') return pack.epByRegion;
  if (dimension === 'PERIL') return pack.epByPeril;
  if (dimension === 'REGION_PERIL') return pack.epByRegionPeril;
  return [];
}

function metricFor(basis: TailBasis): EpMetricKey {
  return basis === 'OEP' ? 'oep' : 'aep';
}

function accretionWord(coverCount: number, accretive: boolean | null): string {
  if (coverCount === 0) return 'No open retro';
  if (accretive == null) return 'No price';
  return accretive ? 'Accretive' : 'Not accretive';
}

function amountAt(share: ShareBasis, full: number | null, line: number | null): number | null {
  return share === 'full' ? full : line;
}

function layerViewHref(programmeId: string | null | undefined): string | null {
  const id = programmeId?.trim() ?? '';
  if (!id) return null;
  return buildAppPath({ tab: 'cms', programmeId: id, subView: 'layers' });
}

function purchaseVerdict(coverCount: number, accretive: boolean | null): string {
  if (coverCount === 0) return 'No open retro';
  if (accretive == null) return 'No price on the retro';
  return accretive ? 'Profit covers this cost' : 'Profit is below this cost';
}

function premiumPerEl(rate: number | null): string {
  if (rate == null) return 'No premium on this layer, so the cost is blank.';
  return `$${fmtNum(rate, 2)} of premium for each $1 of expected loss`;
}

function RetroLayerLink({
  programmeId,
  layerId,
  layerName,
  testId,
}: {
  programmeId: string;
  layerId: string;
  layerName: string;
  testId: string;
}) {
  const href = layerViewHref(programmeId);
  if (!href) return <span>{layerName}</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener"
      data-testid={testId}
      aria-label={`Open ${layerName} in a new window`}
      title={`Open ${layerName} in a new window`}
    >
      {layerName}
    </a>
  );
}

function PurchaseRow({ row, share }: { row: RetroCoverRow; share: ShareBasis }) {
  const href = layerViewHref(row.programmeId);
  const cost = amountAt(share, row.costFull, row.costLine);
  const added = share === 'full' ? row.addedElFull : row.addedElLine;
  const body = (
    <>
      <div className="retro-buy-identity">
        <span className="retro-buy-name">{row.layerName}</span>
        <span className="retro-buy-programme">{row.programmeName}</span>
      </div>
      <div className="retro-buy-fact">
        <div className="retro-buy-label">Cost</div>
        <div className="retro-buy-value">{fmtMoneyM(cost, 2)}</div>
      </div>
      <div className="retro-buy-fact">
        <div className="retro-buy-label">Extra recovery</div>
        <div className="retro-buy-value">{fmtMoneyM(added, 2)}</div>
      </div>
      <p className="retro-buy-rate">{premiumPerEl(row.costPerEl)}</p>
    </>
  );
  if (!href) {
    return <li className="retro-buy">{body}</li>;
  }
  return (
    <li>
      <a
        className="retro-buy"
        href={href}
        target="_blank"
        rel="noopener"
        data-testid={`retro-cover-link-${row.layerId}`}
        aria-label={`Open ${row.layerName} in a new window`}
        title={`Open ${row.layerName} in a new window`}
      >
        {body}
      </a>
    </li>
  );
}

function UpcomingRetroPurchase({
  programmeId,
  book,
  share,
  lineBasisLabel,
}: {
  programmeId: string;
  book: HorizonMarginal;
  share: ShareBasis;
  lineBasisLabel: string;
}) {
  const basis = share === 'full' ? '100% of each layer' : `the line (${lineBasisLabel})`;
  const cost = amountAt(share, book.outwardsCostFull, book.outwardsCostLine);
  const added = share === 'full' ? book.addedElFull : book.addedElLine;
  const accretive = share === 'full' ? book.accretiveFull : book.accretiveLine;
  const verdict = purchaseVerdict(book.covers.length, accretive);
  const tone = book.covers.length === 0 || accretive == null ? '' : accretive ? 'is-cover' : 'is-short';

  return (
    <section className="retro-purchase" data-testid="deal-retro-purchase" aria-label="Upcoming retro purchase">
      <div>
        <h3>Upcoming retro purchase</h3>
        <p className="retro-purchase-note">
          Open retro that is not in force yet. Each layer opens that contract&apos;s layers in a new window. Amounts
          follow the share selected above: {basis}.
        </p>
      </div>
      {book.covers.length === 0 ? (
        <p className="retro-purchase-empty" data-testid="deal-retro-covers">
          No open retro layer on this book.
        </p>
      ) : (
        <>
          <div className="retro-purchase-totals" data-testid="deal-retro-totals">
            <div>
              <div className="retro-buy-label">What it costs</div>
              <div className="retro-buy-value">{fmtMoneyM(cost, 2)}</div>
            </div>
            <div>
              <div className="retro-buy-label">Extra recovery</div>
              <div className="retro-buy-value">{fmtMoneyM(added, 2)}</div>
            </div>
            <div>
              <div className="retro-buy-label">Against this deal&apos;s profit</div>
              <div className={`retro-buy-value ${tone}`}>{verdict}</div>
            </div>
          </div>
          <ul className="retro-purchase-list" data-testid="deal-retro-covers">
            {book.covers.map((row) => (
              <PurchaseRow key={`${row.programmeId}-${row.layerId}`} row={row} share={share} />
            ))}
          </ul>
        </>
      )}
      <div>
        <h4>This deal against that cost</h4>
        {book.layers.length === 0 ? (
          <p className="retro-purchase-empty">No layers roll into the book from this programme.</p>
        ) : (
          <div className="table-wrap">
            <table className="retro-deal-table" data-testid="deal-drag-table">
              <thead>
                <tr>
                  <th>Layer</th>
                  <th className="num">Expected profit</th>
                  <th className="num">Extra recovery</th>
                  <th className="num">Retro cost</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {book.layers.map((row) => {
                  const profit = share === 'full' ? row.profitFull : row.profitLine;
                  const layerAdded = share === 'full' ? row.addedElFull : row.addedElLine;
                  const layerCost = amountAt(share, row.retroCostFull, row.retroCostLine);
                  const layerAccretive = share === 'full' ? row.accretiveFull : row.accretiveLine;
                  return (
                    <tr key={row.layerId}>
                      <td>
                        <RetroLayerLink
                          programmeId={programmeId}
                          layerId={row.layerId}
                          layerName={row.layerName}
                          testId={`deal-layer-link-${row.layerId}`}
                        />
                      </td>
                      <td className="num">{fmtMoneyM(profit, 2)}</td>
                      <td className="num">{fmtMoneyM(layerAdded, 2)}</td>
                      <td className="num">{fmtMoneyM(layerCost, 2)}</td>
                      <td>{purchaseVerdict(book.covers.length, layerAccretive)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}

function caseOf(horizon: HorizonMarginal, netting: Netting, share: ShareBasis): MarginalCase {
  if (netting === 'net' && share === 'line') return horizon.netLine;
  if (netting === 'net') return horizon.netFull;
  if (share === 'line') return horizon.grossLine;
  return horizon.grossFull;
}

function packOf(node: NodeEp | undefined, programme: EpPack, share: ShareBasis): { pack: EpPack; label: string; note: string } {
  if (node && (node.kind === 'SOURCE' || node.kind === 'FILTER')) {
    return {
      pack: share === 'line' ? node.line : node.full,
      label: node.nodeLabel,
      note: node.note,
    };
  }
  return {
    pack: programme,
    label: 'Programme',
    note: 'Layers this programme rolls into the book. A loss source on its own is the rolled-up stream; a filter is what leaves that filter.',
  };
}

export function DealAnalytics({
  programmeId,
  selectedNodeId,
}: {
  programmeId: string;
  selectedNodeId: string | null;
}) {
  const qc = useQueryClient();
  const analyticsQ = useQuery({
    queryKey: ['deal-analytics', programmeId],
    queryFn: () => api.getDealAnalytics(programmeId),
  });
  const [view, setView] = useState<RiskView>('ADJUSTED');
  const [share, setShare] = useState<ShareBasis>('line');
  const [horizon, setHorizon] = useState<BookHorizon>('current');
  const [netting, setNetting] = useState<Netting>('net');
  const [basis, setBasis] = useState<TailBasis>('AEP');
  const [dimension, setDimension] = useState<EpDimension>('TOTAL');
  const [lineDraft, setLineDraft] = useState('');

  const data = analyticsQ.data;
  useEffect(() => {
    if (!data) return;
    setLineDraft(data.estimatedSignedLine == null ? '' : String(Math.round(data.estimatedSignedLine * 1000) / 10));
  }, [data?.programmeId, data?.estimatedSignedLine]);

  const saveLine = useMutation({
    mutationFn: async () => {
      const trimmed = lineDraft.trim();
      const shareValue = trimmed === '' ? null : Number(trimmed) / 100;
      if (shareValue != null && (!Number.isFinite(shareValue) || shareValue < 0 || shareValue > 1)) {
        throw new Error('Estimated signed line is a percent from 0 to 100.');
      }
      return api.updateContract(programmeId, { estimatedSignedLine: shareValue });
    },
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['programmes'] });
      await qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
      await qc.invalidateQueries({ queryKey: ['contracts'] });
    },
  });

  const shown = useMemo(() => {
    if (!data?.views) return null;
    const active = data.views[view] ?? data.views.ADJUSTED;
    const otherKey = view === 'ADJUSTED' ? 'UNADJUSTED' : 'ADJUSTED';
    const other = data.views[otherKey];
    if (!active) return null;
    const programme = share === 'line' ? active.programmeLine : active.programmeFull;
    const otherProgramme = other ? (share === 'line' ? other.programmeLine : other.programmeFull) : null;
    const node = active.nodes.find((n) => n.nodeId === selectedNodeId);
    const otherNode = other?.nodes.find((n) => n.nodeId === selectedNodeId);
    const primary = packOf(node, programme, share);
    const comparison = other
      ? packOf(otherNode, otherProgramme ?? programme, share).pack
      : null;
    const book = horizon === 'planned' ? active.planned : active.current;
    const marginal = caseOf(book, netting, share);
    const viewOrder: RiskView[] = view === 'ADJUSTED' ? ['ADJUSTED', 'UNADJUSTED'] : ['UNADJUSTED', 'ADJUSTED'];
    const marginalViews: MatchedEpView[] = viewOrder.flatMap((key) => {
      const analytics = data.views[key];
      if (!analytics) return [];
      const horizonBook = horizon === 'planned' ? analytics.planned : analytics.current;
      return [{
        label: key === 'ADJUSTED' ? 'Adjusted' : 'Unadjusted',
        epDeltas: caseOf(horizonBook, netting, share).epDeltas,
      }];
    });
    return { active, primary, comparison, book, marginal, marginalViews };
  }, [data, view, share, horizon, netting, selectedNodeId]);

  return (
    <div className="card" data-testid="deal-analytics">
      <div className="card-title">
        <span>Deal analytics</span>
        <span style={{ color: 'var(--text-muted)', fontSize: 11 }}>
          {data ? `${data.lineBasisLabel} · solver tail ${data.solverBasis}` : 'Programme EP and marginal impact'}
        </span>
      </div>

      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'flex-end', marginBottom: 12 }}>
        <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
          Estimated signed line %
          <input
            aria-label="Estimated signed line percent"
            data-testid="estimated-signed-line"
            type="number"
            min={0}
            max={100}
            step={0.1}
            value={lineDraft}
            onChange={(e) => setLineDraft(e.target.value)}
            placeholder="Written until set"
            style={{ display: 'block', width: 140, marginTop: 4 }}
          />
        </label>
        <button
          type="button"
          className="btn"
          data-testid="save-estimated-signed-line"
          disabled={saveLine.isPending || !data}
          onClick={() => saveLine.mutate()}
        >
          {saveLine.isPending ? 'Saving…' : 'Save line'}
        </button>
        <span style={{ fontSize: 11, color: 'var(--text-muted)', maxWidth: 520 }}>
          {data?.lineBasis === 'SIGNED'
            ? 'Bound positions stay in the current book at the signed line. This field is for a deal that is written and not yet signed.'
            : 'A written deal that is not signed contributes to the planned book at this line. Leave it empty to use the written line.'}
        </span>
      </div>
      {saveLine.isError && (
        <div className="error-banner" style={{ marginBottom: 10 }}>
          {saveLine.error instanceof Error ? saveLine.error.message : 'Could not save the estimated signed line.'}
        </div>
      )}

      {analyticsQ.isPending && <p style={{ fontSize: 12 }}>Reading the trial curves…</p>}
      {analyticsQ.isError && (
        <div className="error-banner">
          {analyticsQ.error instanceof Error ? analyticsQ.error.message : 'Deal analytics could not be loaded.'}
        </div>
      )}

      {data && shown && (
        <>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
            <select aria-label="Uplift view" data-testid="deal-view" value={view} onChange={(e) => setView(e.target.value as RiskView)}>
              <option value="ADJUSTED">Adjusted (after uplift)</option>
              <option value="UNADJUSTED">Unadjusted (before uplift)</option>
            </select>
            <select aria-label="Share aggregation" data-testid="deal-share" value={share} onChange={(e) => setShare(e.target.value as ShareBasis)}>
              <option value="full">100% (whole layer)</option>
              <option value="line">At the line ({data.lineBasisLabel})</option>
            </select>
            <select aria-label="Portfolio horizon" data-testid="deal-horizon" value={horizon} onChange={(e) => setHorizon(e.target.value as BookHorizon)}>
              <option value="current">Versus current portfolio</option>
              <option value="planned">Versus planned portfolio</option>
            </select>
            <select aria-label="Net or gross" data-testid="deal-netting" value={netting} onChange={(e) => setNetting(e.target.value as Netting)}>
              <option value="net">Net of in-force retro</option>
              <option value="gross">Gross</option>
            </select>
            <select aria-label="Tail basis" data-testid="deal-tail-basis" value={basis} onChange={(e) => setBasis(e.target.value as TailBasis)}>
              <option value="AEP">AEP — full-year total</option>
              <option value="OEP">OEP — largest event in the year</option>
            </select>
            <select aria-label="EP split" data-testid="deal-dimension" value={dimension} onChange={(e) => setDimension(e.target.value as EpDimension)}>
              <option value="TOTAL">Programme</option>
              <option value="PERIL">By peril</option>
              <option value="REGION">By region</option>
              <option value="REGION_PERIL">Peril by region</option>
            </select>
          </div>
          <p style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 0 }} data-testid="deal-solver-note">
            {data.solverNote} {shown.primary.note}
          </p>

          <div className="grid-kpi" style={{ marginBottom: 12 }}>
            <div className="kpi">
              <div className="kpi-label">Expected profit</div>
              <div className="kpi-val">{fmtMoneyM(shown.primary.pack.expectedProfit, 2)}</div>
              <div className="kpi-sub">EL {fmtMoneyM(shown.primary.pack.expectedLoss, 2)} · premium {fmtMoneyM(shown.primary.pack.premium, 2)}</div>
            </div>
            <div className="kpi" data-testid="deal-marginal-profit">
              <div className="kpi-label">Portfolio profit, with minus without</div>
              <div className="kpi-val" style={{ color: shown.marginal.returnImproves ? 'var(--positive)' : 'var(--text)' }}>
                {fmtMoneyM(shown.marginal.deltaProfit, 2)}
              </div>
              <div className="kpi-sub">
                {shown.marginal.returnImproves ? 'Expected return improves' : 'Expected return does not improve'}
                {' · '}
                with {fmtMoneyM(shown.marginal.withProfit, 2)} / without {fmtMoneyM(shown.marginal.withoutProfit, 2)}
              </div>
            </div>
            <div className="kpi" data-testid="deal-retro-drag">
              <div className="kpi-label">Outwards retro vs profit</div>
              <div className="kpi-val">
                {accretionWord(shown.book.covers.length, share === 'full' ? shown.book.accretiveFull : shown.book.accretiveLine)}
              </div>
              <div className="kpi-sub">
                Profit {fmtMoneyM(share === 'line' ? shown.active.programmeLine.expectedProfit : shown.active.programmeFull.expectedProfit, 2)}
                {' · '}
                retro cost {fmtMoneyM(share === 'full' ? shown.book.outwardsCostFull : shown.book.outwardsCostLine, 2)}
                {' · '}
                added EL {fmtMoneyM(share === 'full' ? shown.book.addedElFull : shown.book.addedElLine, 2)}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Net to gross premium</div>
              <div className="kpi-val">{fmtMoneyM(shown.marginal.netPremiumWith, 2)}</div>
              <div className="kpi-sub">Gross {fmtMoneyM(shown.marginal.grossPremiumWith, 2)} · hedge premium {fmtMoneyM(shown.marginal.hedgePremium, 2)}</div>
            </div>
          </div>

          <div style={{ fontWeight: 600, fontSize: 12, marginBottom: 6 }}>{shown.primary.label} exceedance</div>
          <PortfolioEpChart
            epCurve={shown.primary.pack.epCurve}
            comparisonEpCurve={shown.comparison?.epCurve}
            slices={slicesFor(shown.primary.pack, dimension)}
            dimension={dimension}
            metric={metricFor(basis)}
            primaryLabel={view === 'ADJUSTED' ? 'Adjusted' : 'Unadjusted'}
            comparisonLabel={view === 'ADJUSTED' ? 'Unadjusted' : 'Adjusted'}
            currency={data.currency}
            pairMeasures
          />

          <div style={{ fontWeight: 600, fontSize: 12, margin: '14px 0 6px' }} data-testid="deal-marginal">
            {horizon === 'current' ? 'Current' : 'Planned'} book, with this deal and without it
            {' · '}
            {netting === 'net' ? 'net' : 'gross'}
            {' · '}
            {share === 'full' ? '100%' : 'at the line'}
            {' · '}
            adjusted and unadjusted, AEP and OEP
          </div>
          <div data-testid="deal-marginal-chart">
            <PortfolioCompareEpChart
              epDeltas={shown.marginal.epDeltas}
              labelA="With deal"
              labelB="Without deal"
              curveMode="matched"
              views={shown.marginalViews}
              currency={data.currency}
            />
          </div>
          <div className="table-wrap" style={{ marginTop: 8 }}>
            <table className="dense-table" data-testid="deal-marginal-table">
              <thead>
                <tr>
                  <th>Return</th>
                  <th className="num">Without {basis}</th>
                  <th className="num">With {basis}</th>
                  <th className="num">Delta</th>
                  <th className="num">Without TVaR</th>
                  <th className="num">With TVaR</th>
                </tr>
              </thead>
              <tbody>
                {shown.marginal.epDeltas.map((row) => {
                  const lossA = basis === 'OEP' ? row.oepA : row.aepA;
                  const lossB = basis === 'OEP' ? row.oepB : row.aepB;
                  const lossD = basis === 'OEP' ? row.deltaOep : row.deltaAep;
                  const tvA = basis === 'OEP' ? row.oepTvarA : row.aepTvarA;
                  const tvB = basis === 'OEP' ? row.oepTvarB : row.aepTvarB;
                  return (
                    <tr key={row.returnPeriod}>
                      <td>1-in-{fmtNum(row.returnPeriod, 0)}</td>
                      <td className="num">{fmtMoneyM(lossB, 2)}</td>
                      <td className="num">{fmtMoneyM(lossA, 2)}</td>
                      <td className="num">{fmtMoneyM(lossD, 2)}</td>
                      <td className="num">{fmtMoneyM(tvB, 2)}</td>
                      <td className="num">{fmtMoneyM(tvA, 2)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <UpcomingRetroPurchase
            programmeId={data.programmeId}
            book={shown.book}
            share={share}
            lineBasisLabel={data.lineBasisLabel}
          />
          {data.limitations.length > 0 && (
            <ul style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 0 }}>
              {data.limitations.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          )}
          <p style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Written {fmtPct(data.writtenLine * 100, 1)} · signed {fmtPct(data.signedLine * 100, 1)}
            {data.estimatedSignedLine != null ? ` · estimated signed ${fmtPct(data.estimatedSignedLine * 100, 1)}` : ''}
          </p>
        </>
      )}
    </div>
  );
}
