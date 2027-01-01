import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { EpPack, HorizonMarginal, MarginalCase, NodeEp, RetroCoverRow } from '../types/dealAnalytics';
import type { PortfolioEpSlice } from '../types/contracts';
import { fmtNum, fmtPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { buildAppPath } from '../utils/urlRouting';
import { DealRocProfile } from './DealRocProfile';
import { SortableTh } from './SortableTh';
import { PortfolioCompareEpChart, PortfolioEpChart, type EpDimension, type EpMetricKey, type MatchedEpView } from './PortfolioEpChart';

type RiskView = 'ADJUSTED' | 'UNADJUSTED';
type ShareBasis = 'full' | 'line';
type BookHorizon = 'current' | 'planned';
type Netting = 'gross' | 'net';
type TailBasis = 'AEP' | 'OEP';
type LossStatistic = 'exceedance' | 'tvar';

function slicesFor(pack: EpPack, dimension: EpDimension): PortfolioEpSlice[] {
  if (dimension === 'REGION') return pack.epByRegion;
  if (dimension === 'PERIL') return pack.epByPeril;
  if (dimension === 'REGION_PERIL') return pack.epByRegionPeril;
  return [];
}

function metricFor(basis: TailBasis, statistic: LossStatistic): EpMetricKey {
  if (basis === 'OEP') return statistic === 'tvar' ? 'oepTvar' : 'oep';
  return statistic === 'tvar' ? 'aepTvar' : 'aep';
}

function statisticLabel(statistic: LossStatistic): string {
  return statistic === 'tvar' ? 'TVaR' : 'exceedance';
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

function premiumPerEl(rate: number | null, currency: string): string {
  if (rate == null) return 'No premium on this layer, so the cost is blank.';
  const { mark } = moneyIn(currency);
  return `${mark}${fmtNum(rate, 2)} of premium for each ${mark}1 of expected loss`;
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

function PurchaseRow({ row, share, currency }: { row: RetroCoverRow; share: ShareBasis; currency: string }) {
  const { fmtMoneyM } = moneyIn(currency);
  const href = layerViewHref(row.programmeId);
  const programmeName = row.programmeName.trim();
  const cost = amountAt(share, row.costFull, row.costLine);
  const added = share === 'full' ? row.addedElFull : row.addedElLine;
  const body = (
    <>
      <div className="retro-buy-identity">
        <span className="retro-buy-name">{row.layerName}</span>
        {programmeName ? <span className="retro-buy-programme">{programmeName}</span> : null}
      </div>
      <div className="retro-buy-fact">
        <div className="retro-buy-label">Cost</div>
        <div className="retro-buy-value">{fmtMoneyM(cost, 2)}</div>
      </div>
      <div className="retro-buy-fact">
        <div className="retro-buy-label">Extra recovery</div>
        <div className="retro-buy-value">{fmtMoneyM(added, 2)}</div>
      </div>
      <p className="retro-buy-rate">{premiumPerEl(row.costPerEl, currency)}</p>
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
        aria-label={`Open ${row.layerName} on ${programmeName || row.programmeId}`}
        title={`Open ${programmeName || row.programmeId} in a new window`}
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
  currency,
}: {
  programmeId: string;
  book: HorizonMarginal;
  share: ShareBasis;
  lineBasisLabel: string;
  currency: string;
}) {
  const { fmtMoneyM } = moneyIn(currency);
  const [dragSort, setDragSort] = useState<TableSort | null>(null);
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
              <PurchaseRow key={`${row.programmeId}-${row.layerId}`} row={row} share={share} currency={currency} />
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
                  <SortableTh column="layer" sort={dragSort} onSort={(column) => setDragSort((current) => toggleSort(current, column))}>Layer</SortableTh>
                  <SortableTh column="profit" sort={dragSort} onSort={(column) => setDragSort((current) => toggleSort(current, column))} className="num">Expected profit</SortableTh>
                  <SortableTh column="recovery" sort={dragSort} onSort={(column) => setDragSort((current) => toggleSort(current, column))} className="num">Extra recovery</SortableTh>
                  <SortableTh column="cost" sort={dragSort} onSort={(column) => setDragSort((current) => toggleSort(current, column))} className="num">Retro cost</SortableTh>
                  <SortableTh column="result" sort={dragSort} onSort={(column) => setDragSort((current) => toggleSort(current, column))}>Result</SortableTh>
                </tr>
              </thead>
              <tbody>
                {sortBy(book.layers, dragSort, (row, column) => {
                  const profit = share === 'full' ? row.profitFull : row.profitLine;
                  const layerAdded = share === 'full' ? row.addedElFull : row.addedElLine;
                  const layerCost = amountAt(share, row.retroCostFull, row.retroCostLine);
                  const layerAccretive = share === 'full' ? row.accretiveFull : row.accretiveLine;
                  if (column === 'layer') return row.layerName;
                  if (column === 'profit') return profit;
                  if (column === 'recovery') return layerAdded;
                  if (column === 'cost') return layerCost;
                  if (column === 'result') return purchaseVerdict(book.covers.length, layerAccretive);
                  return null;
                }).map((row) => {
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
  defaultOpen = true,
  dagSettled = true,
  queued = false,
}: {
  programmeId: string;
  selectedNodeId: string | null;
  defaultOpen?: boolean;
  /** Hold deal-analytics until the fast studio DAG query has finished so it never head-of-line blocks layer stats. */
  dagSettled?: boolean;
  /** True while a save/reprice is waiting for DAG eval to settle before triggering analytics refetch. */
  queued?: boolean;
}) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(defaultOpen);
  const analyticsQ = useQuery({
    queryKey: ['deal-analytics', programmeId],
    queryFn: () => api.getDealAnalytics(programmeId),
    enabled: dagSettled,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
  const programmeQ = useQuery({
    queryKey: ['programmes', programmeId, 'version'],
    queryFn: () => api.getProgramme(programmeId),
  });
  const [view, setView] = useState<RiskView>('ADJUSTED');
  const [share, setShare] = useState<ShareBasis>('line');
  const [horizon, setHorizon] = useState<BookHorizon>('current');
  const [netting, setNetting] = useState<Netting>('net');
  const [basis, setBasis] = useState<TailBasis>('AEP');
  const [statistic, setStatistic] = useState<LossStatistic>('exceedance');
  const [dimension, setDimension] = useState<EpDimension>('TOTAL');
  const [lineDraft, setLineDraft] = useState('');
  const [modelSort, setModelSort] = useState<TableSort | null>(null);

  const data = analyticsQ.data;
  const { fmtMoneyM } = moneyIn(data?.currency);
  useEffect(() => {
    if (!data) return;
    setLineDraft(data.estimatedSignedLine == null ? '' : String(Math.round(data.estimatedSignedLine * 1000) / 10));
  }, [data?.programmeId, data?.estimatedSignedLine]);

  const saveRetro = useMutation({
    mutationFn: (eligible: boolean) =>
      api.updateContract(programmeId, { retroEligible: eligible, expectedVersion: programmeQ.data?.version }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
      await qc.invalidateQueries({ queryKey: ['contracts'] });
      await qc.invalidateQueries({ queryKey: ['programmes'] });
      await qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
      await qc.invalidateQueries({ queryKey: ['portfolio'] });
    },
  });

  const saveModelView = useMutation({
    mutationFn: (vendor: 'RMS' | 'AIR') =>
      api.updateContract(programmeId, { activeModelView: vendor, expectedVersion: programmeQ.data?.version }),
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
      await qc.invalidateQueries({ queryKey: ['programmes'] });
      await qc.invalidateQueries({ queryKey: ['contracts'] });
      await qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
    },
  });

  const saveLine = useMutation({
    mutationFn: async () => {
      const trimmed = lineDraft.trim();
      const shareValue = trimmed === '' ? null : Number(trimmed) / 100;
      if (shareValue != null && (!Number.isFinite(shareValue) || shareValue < 0 || shareValue > 1)) {
        throw new Error('Estimated signed line is a percent from 0 to 100.');
      }
      return api.updateContract(programmeId, { estimatedSignedLine: shareValue, expectedVersion: programmeQ.data?.version });
    },
    onSuccess: async () => {
      await qc.invalidateQueries({ queryKey: ['programmes'] });
      await qc.invalidateQueries({ queryKey: ['deal-analytics', programmeId] });
      await qc.invalidateQueries({ queryKey: ['contracts'] });
      await qc.invalidateQueries({ queryKey: ['contractDossier', programmeId] });
      await qc.invalidateQueries({ queryKey: ['contractLayers', programmeId] });
    },
  });

  const shown = useMemo(() => {
    if (!data?.views) return null;
    const active = data.views[view] ?? data.views.ADJUSTED;
    if (!active) return null;
    const programme = share === 'line' ? active.programmeLine : active.programmeFull;
    const node = active.nodes.find((n) => n.nodeId === selectedNodeId);
    const primary = packOf(node, programme, share);
    const book = horizon === 'planned' ? active.planned : active.current;
    const marginal = caseOf(book, netting, share);
    const marginalViews: MatchedEpView[] = [{
      label: view === 'ADJUSTED' ? 'Adjusted' : 'Unadjusted',
      epDeltas: marginal.epDeltas,
    }];
    return { active, primary, book, marginal, marginalViews };
  }, [data, view, share, horizon, netting, selectedNodeId]);

  const lineHint = data?.lineBasis === 'SIGNED'
    ? 'Bound positions stay at the signed line. This field is for a written deal that is not signed yet.'
    : 'A written deal that is not signed uses this line on the planned book. Leave it empty to use the written line.';

  const isCalculating = analyticsQ.isFetching || queued || !dagSettled;

  return (
    <div className={`card deal-analytics${open ? ' is-open' : ''}`} data-testid="deal-analytics">
      <div className="uplift-summary" style={{ marginBottom: open ? 8 : 0 }}>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="uplift-toggle"
            aria-expanded={open}
            data-testid="deal-analytics-toggle"
            onClick={() => setOpen((v) => !v)}
          >
            Deal analytics
          </button>
          {isCalculating && (
            <span className="studio-calc-pill" role="status" aria-live="polite" data-testid="deal-analytics-calculating">
              <span className="studio-calc-spinner" aria-hidden="true" />
              Calculating analytics…
            </span>
          )}
        </span>
        <span className="deal-title-meta">
          {data
            ? `${data.lineBasisLabel} · solver tail ${data.solverBasis} · written ${fmtPct(data.writtenLine * 100, 1)} · signed ${fmtPct(data.signedLine * 100, 1)}${data.estimatedSignedLine != null ? ` · est. ${fmtPct(data.estimatedSignedLine * 100, 1)}` : ''}`
            : 'Programme EP and marginal impact'}
        </span>
      </div>

      {open ? (
        <>

      {data?.retroEligibilityApplies && (
        <div className="deal-toolbar">
          <label
            className="deal-retro-toggle"
            title="Turn this on to re-price in-place UNL retro with this deal on the With Deal net view. Turn it off to leave those recoveries unchanged."
          >
            <input
              type="checkbox"
              aria-label="Eligible for in-place retro"
              data-testid="retro-eligible-toggle"
              checked={Boolean(data.retroEligible)}
              disabled={saveRetro.isPending}
              onChange={(e) => saveRetro.mutate(e.target.checked)}
            />
            Eligible for in-place retro
          </label>
        </div>
      )}
      {data?.retroEligibilityApplies && (
        <p className="deal-note" data-testid="retro-eligible-note">
          {data.retroEligible
            ? 'With Deal net re-prices in-place UNL retro that includes this programme.'
            : 'With Deal net leaves in-place UNL retro unchanged. Inwards retro and ILWs start out.'}
          {saveRetro.isPending ? ' Saving…' : ''}
        </p>
      )}
      {saveLine.isError && (
        <div className="error-banner" style={{ marginBottom: 10 }}>
          {saveLine.error instanceof Error ? saveLine.error.message : 'Could not save the estimated signed line.'}
        </div>
      )}
      {saveRetro.isError && (
        <div className="error-banner" style={{ marginBottom: 10 }}>
          {saveRetro.error instanceof Error ? saveRetro.error.message : 'Could not save in-place retro eligibility.'}
        </div>
      )}

      {analyticsQ.isPending && <p style={{ fontSize: 12 }}>Reading the trial curves…</p>}
      {analyticsQ.isError && (
        <div className="error-banner">
          {analyticsQ.error instanceof Error ? analyticsQ.error.message : 'Deal analytics could not be loaded.'}
        </div>
      )}

      {data && shown && (
        <div style={{ opacity: analyticsQ.isFetching ? 0.55 : 1, transition: 'opacity 0.15s ease' }}>
          <div className="deal-toolbar">
            <select aria-label="Uplift view" title="Adjusted is after uplift. Unadjusted is before uplift." data-testid="deal-view" value={view} onChange={(e) => setView(e.target.value as RiskView)}>
              <option value="ADJUSTED">Adjusted</option>
              <option value="UNADJUSTED">Unadjusted</option>
            </select>
            {(programmeQ.data?.modelViews?.length ?? 0) > 0 &&
            !programmeQ.data?.graph?.nodes?.some(
              (n) => n.nodeType === 'LOSS_SOURCE' && Array.isArray(n.params?.selectedJobIds),
            ) && (
              <select
                aria-label="Model view"
                title="AIR or RMS prices this deal. Adjusted and Unadjusted still apply on top of the selected model."
                data-testid="deal-model-view"
                value={programmeQ.data?.activeModelView ?? programmeQ.data?.modelViews?.[0]?.vendor ?? ''}
                onChange={(e) => saveModelView.mutate(e.target.value as 'RMS' | 'AIR')}
              >
                {(programmeQ.data?.modelViews ?? []).map((item) => (
                  <option key={item.vendor} value={item.vendor}>
                    {item.vendor}
                  </option>
                ))}
              </select>
            )}
            <select aria-label="Share aggregation" title={`100% is the whole layer. At the line uses the ${data.lineBasisLabel.toLowerCase()}.`} data-testid="deal-share" value={share} onChange={(e) => setShare(e.target.value as ShareBasis)}>
              <option value="full">100%</option>
              <option value="line">At the line</option>
            </select>
            <select aria-label="Portfolio horizon" title="Compare this deal with the current book or the planned book." data-testid="deal-horizon" value={horizon} onChange={(e) => setHorizon(e.target.value as BookHorizon)}>
              <option value="current">Current book</option>
              <option value="planned">Planned book</option>
            </select>
            <select aria-label="Net or gross" title="Net subtracts in-force retro. Gross does not." data-testid="deal-netting" value={netting} onChange={(e) => setNetting(e.target.value as Netting)}>
              <option value="net">Net</option>
              <option value="gross">Gross</option>
            </select>
            <select aria-label="Tail basis" title="AEP is the full-year total. OEP is the largest event in the year, and it is a view only." data-testid="deal-tail-basis" value={basis} onChange={(e) => setBasis(e.target.value as TailBasis)}>
              <option value="AEP">AEP</option>
              <option value="OEP">OEP</option>
            </select>
            <select
              aria-label="Loss statistic"
              title="Exceedance is the loss at the return period. TVaR is the average beyond it."
              data-testid="deal-loss-statistic"
              value={statistic}
              onChange={(e) => setStatistic(e.target.value as LossStatistic)}
            >
              <option value="exceedance">Exceedance</option>
              <option value="tvar">TVaR</option>
            </select>
            <select aria-label="EP split" data-testid="deal-dimension" value={dimension} onChange={(e) => setDimension(e.target.value as EpDimension)}>
              <option value="TOTAL">Programme</option>
              <option value="PERIL">By peril</option>
              <option value="REGION">By region</option>
              <option value="REGION_PERIL">Peril by region</option>
            </select>
          </div>
          <p className="deal-note" data-testid="deal-solver-note">
            {data.solverNote} {shown.primary.note}
          </p>
          {(programmeQ.data?.modelViews?.length ?? 0) > 0 &&
            !programmeQ.data?.graph?.nodes?.some(
              (n) => n.nodeType === 'LOSS_SOURCE' && Array.isArray(n.params?.selectedJobIds),
            ) && (
            <div className="table-wrap">
              <table data-testid="deal-model-views">
                <thead>
                  <tr>
                    <SortableTh column="vendor" sort={modelSort} onSort={(column) => setModelSort((current) => toggleSort(current, column))}>Vendor</SortableTh>
                    <SortableTh column="native" sort={modelSort} onSort={(column) => setModelSort((current) => toggleSort(current, column))}>Native table</SortableTh>
                    <SortableTh column="book" sort={modelSort} onSort={(column) => setModelSort((current) => toggleSort(current, column))}>Book view</SortableTh>
                    <SortableTh column="format" sort={modelSort} onSort={(column) => setModelSort((current) => toggleSort(current, column))}>Format</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {sortBy(programmeQ.data?.modelViews ?? [], modelSort, (row, column) => {
                    if (column === 'native') return row.nativeSimSetId;
                    if (column === 'book') return row.bookSimSetId;
                    if (column === 'format') return row.sourceFormat;
                    return row.vendor;
                  }).map((row) => (
                    <tr key={row.vendor}>
                      <td>{row.vendor}</td>
                      <td>{row.nativeSimSetId}</td>
                      <td>{row.bookSimSetId}</td>
                      <td>{row.sourceFormat}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          <div className="grid-kpi">
            <div className="kpi">
              <div className="kpi-label">Expected profit</div>
              <div className="kpi-val">{data.noLossData ? 'unknown' : fmtMoneyM(shown.primary.pack.expectedProfit, 2)}</div>
              <div className="kpi-sub">
                EL {data.noLossData ? 'unknown' : fmtMoneyM(shown.primary.pack.expectedLoss, 2)}
                {!data.noLossData && shown.primary.pack.premium > 1e-6 && (
                  <>
                    {' · '}Upfront LR {fmtPct((shown.primary.pack.expectedLoss / shown.primary.pack.premium) * 100, 1)}
                    {shown.primary.pack.premium + (shown.primary.pack.expectedRip ?? 0) > 1e-6 && (
                      <>
                        {' · '}Total LR{' '}
                        {fmtPct(
                          (shown.primary.pack.expectedLoss /
                            (shown.primary.pack.premium + (shown.primary.pack.expectedRip ?? 0))) *
                            100,
                          1,
                        )}
                      </>
                    )}
                  </>
                )}
                {' · '}premium {fmtMoneyM(shown.primary.pack.premium, 2)}
              </div>
              {data.noLossData && (
                <div className="kpi-sub">No loss file. Expected loss is unknown, not zero.</div>
              )}
            </div>
            <div className="kpi" data-testid="deal-marginal-profit">
              <div className="kpi-label">Portfolio profit, with minus without</div>
              <div className="kpi-val" style={{ color: shown.marginal.returnImproves ? 'var(--positive)' : 'var(--text)' }}>
                {fmtMoneyM(shown.marginal.deltaProfit, 2)}
              </div>
              <div className="kpi-sub">
                {shown.marginal.returnImproves ? 'Expected return improves' : 'Expected return does not improve'}
                {' · '}
                With Deal {fmtMoneyM(shown.marginal.withProfit, 2)} · Without Deal {fmtMoneyM(shown.marginal.withoutProfit, 2)}
              </div>
            </div>
            <div className="kpi" data-testid="deal-retro-drag">
              <div className="kpi-label">Outwards retro vs profit</div>
              <div className="kpi-val">
                {accretionWord(shown.book.covers.length, share === 'full' ? shown.book.accretiveFull : shown.book.accretiveLine)}
              </div>
              <div className="kpi-sub">
                Profit {data.noLossData ? 'unknown' : fmtMoneyM(share === 'line' ? shown.active.programmeLine.expectedProfit : shown.active.programmeFull.expectedProfit, 2)}
                {' · '}
                retro cost {fmtMoneyM(share === 'full' ? shown.book.outwardsCostFull : shown.book.outwardsCostLine, 2)}
                {' · '}
                added EL {data.noLossData ? 'unknown' : fmtMoneyM(share === 'full' ? shown.book.addedElFull : shown.book.addedElLine, 2)}
              </div>
            </div>
            <div className="kpi">
              <div className="kpi-label">Net to gross premium</div>
              <div className="kpi-val">{fmtMoneyM(shown.marginal.netPremiumWith, 2)}</div>
              <div className="kpi-sub">Gross {fmtMoneyM(shown.marginal.grossPremiumWith, 2)} · hedge premium {fmtMoneyM(shown.marginal.hedgePremium, 2)}</div>
            </div>
          </div>

          <DealRocProfile
            profile={shown.marginal.portfolioRoc}
            tail={basis}
            currency={data.currency}
            epDeltas={shown.marginal.epDeltas}
            charts={(
              <>
                <section>
                  <div className="deal-chart-title">
                    Standalone {basis} {statisticLabel(statistic)}
                  </div>
                  <PortfolioEpChart
                    epCurve={shown.primary.pack.epCurve}
                    slices={slicesFor(shown.primary.pack, dimension)}
                    dimension={dimension}
                    metric={metricFor(basis, statistic)}
                    primaryLabel={view === 'ADJUSTED' ? 'Adjusted' : 'Unadjusted'}
                    currency={data.currency}
                    pairMeasures
                    compact
                  />
                </section>
                <section>
                  <div className="deal-chart-title" data-testid="deal-marginal">
                    Portfolio {basis} {statisticLabel(statistic)}
                  </div>
                  <div data-testid="deal-marginal-chart">
                    <PortfolioCompareEpChart
                      epDeltas={shown.marginal.epDeltas}
                      labelA="With Deal"
                      labelB="Without Deal"
                      curveMode="matched"
                      views={shown.marginalViews}
                      metric={metricFor(basis, statistic)}
                      currency={data.currency}
                      compact
                    />
                  </div>
                </section>
              </>
            )}
          />

          <UpcomingRetroPurchase
            programmeId={data.programmeId}
            book={shown.book}
            share={share}
            lineBasisLabel={data.lineBasisLabel}
            currency={data.currency}
          />
          {data.limitations.length > 0 && (
            <ul className="deal-limits">
              {data.limitations.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          )}
        </div>
      )}
        </>
      ) : null}
    </div>
  );
}
