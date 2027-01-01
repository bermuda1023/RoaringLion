import { useMemo, useState } from 'react';
import type { OptimizerCandidatesPage, OptimizerLayerCatalogItem } from '../types/contracts';
import { fmtInt, fmtRatioPct, type MoneyFormat } from '../utils/format';
import { useBookMoney } from '../utils/moneyContext';
import { LABEL_SEP } from '../utils/nodeLabels';
import {
  clampSharePct,
  computeLayerCapital1xM,
  isHedgeDirection,
  isInForceHedgeLayer,
  normalizeLayerBound,
  type RowConflictHighlight,
} from '../utils/optimizerConstraints';
import { isOffRiskStatus } from '../utils/optimizerStatuses';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { LayerStatusBadge } from './DealStatusBadge';
import { SortableTh } from './SortableTh';

export interface LayerBoundState {
  minPct: number;
  maxPct: number;
  locked: boolean;
  excluded?: boolean;
  /** The user unlocked this hedge or edited its size. Book-wide presets do not set this. */
  sized?: boolean;
  minLimitM?: number | null;
  maxLimitM?: number | null;
  minPremiumM?: number | null;
  maxPremiumM?: number | null;
}

export function defaultLayerBound(layer: OptimizerLayerCatalogItem): LayerBoundState {
  const minPct = clampSharePct(layer.defaultMinShare * 100);
  const maxPct = Math.max(minPct, clampSharePct(Math.min(1, layer.defaultMaxShare) * 100));
  return {
    minPct,
    maxPct,
    locked: false,
    excluded: false,
  };
}

/** Structure name before the terms, e.g. "SCS Occ XL" from "SCS Occ XL — 30m xs 35m". */
export function shortLayerLabel(layer: Pick<OptimizerLayerCatalogItem, 'layerName' | 'layerStructure'>): string {
  const raw = (layer.layerName || '').trim();
  const head = raw.split(LABEL_SEP)[0]?.trim() || raw;
  if (head) return head;
  const named: Record<string, string> = {
    OCCURRENCE: 'Occ XL',
    AGGREGATE: 'Agg XL',
    ILW: 'ILW',
    QUOTA_SHARE: 'QS',
  };
  return (layer.layerStructure && named[layer.layerStructure]) || 'Layer';
}

function moneyText(value: number | null | undefined, digits: number, fmtMoneyM: MoneyFormat['fmtMoneyM']): string {
  if (value == null || !Number.isFinite(value)) return '—';
  return fmtMoneyM(value, digits);
}

/**
 * Rows the table lists. In-force and quoted hedges are pinned on every page. The retro hedge
 * candidate is a decision variable, not a deal, so a deal search leaves it out.
 */
export function listedLayers(page: OptimizerCandidatesPage | undefined): OptimizerLayerCatalogItem[] {
  if (!page) return [];
  // Pinned hedges are not paged. On a page past the last programme they would
  // look like that page's rows and hide the go-back message.
  if (page.matchedProgrammes > 0 && page.programmeIds.length === 0) return [];
  const seen = new Set<string>();
  const rows: OptimizerLayerCatalogItem[] = [];
  for (const layer of [...(page.inForceHedgeLayers ?? []), ...(page.openHedgeLayers ?? []), ...page.layers]) {
    if (seen.has(layer.layerKey) || layer.layerKey === 'cand-retro-ilw-fl') continue;
    seen.add(layer.layerKey);
    rows.push(layer);
  }
  if (page.retroCandidate && !page.search && !seen.has(page.retroCandidate.layerKey)) {
    rows.push(page.retroCandidate);
  }
  return rows;
}

/** Longest search the candidates endpoint accepts. */
const MAX_SEARCH_LENGTH = 120;
const COLUMN_COUNT = 10;

function emptyMessage(page: OptimizerCandidatesPage): string {
  if (page.matchedProgrammes > 0 && page.programmeIds.length === 0) {
    return 'This page is past the last programme. Go back a page.';
  }
  if (page.matchedProgrammes > 0) return 'The programmes on this page have no layer that rolls up into a portfolio.';
  if (page.search) return `No deal in the selected statuses matches “${page.search}”.`;
  return 'No deal has a selected status. Tick another status above.';
}

interface OptimizerCandidatesTableProps {
  page: OptimizerCandidatesPage | undefined;
  /** True while `page` is the previous answer, shown until the one for the current filter arrives. */
  isPreviousPage: boolean;
  /** Offset and page size of the request in flight or shown, so paging never starts from a stale page. */
  offset: number;
  pageSize: number;
  isFetching: boolean;
  error: Error | null;
  onRetry: () => void;
  search: string;
  onSearch: (value: string) => void;
  onPage: (offset: number) => void;
  bounds: Record<string, LayerBoundState>;
  onBoundChange: (layerKey: string, next: LayerBoundState) => void;
  rowConflicts?: Record<string, RowConflictHighlight>;
  /** When on, an in-force hedge the user has not unlocked displays locked at its current line. */
  keepInForceHedges?: boolean;
}

function openHedgeWithLine(layer: OptimizerLayerCatalogItem): boolean {
  return (
    layer.layerKey !== 'cand-retro-ilw-fl' &&
    isHedgeDirection(layer.direction) &&
    !isInForceHedgeLayer(layer) &&
    layer.currentShare > 1e-9
  );
}

/** Locked at the current line until the user sets a bound. A forced in-force row ignores a leftover band. */
function displayedBound(
  layer: OptimizerLayerCatalogItem,
  stored: LayerBoundState | undefined,
  keepInForceHedges: boolean,
): LayerBoundState {
  const cur = clampSharePct(layer.currentShare * 100);
  const forced = keepInForceHedges && isInForceHedgeLayer(layer) && !stored?.sized;
  if (forced || (!stored && openHedgeWithLine(layer))) {
    return { minPct: cur, maxPct: cur, locked: true, excluded: false };
  }
  return stored ?? defaultLayerBound(layer);
}

interface ListedRow {
  layer: OptimizerLayerCatalogItem;
  bound: LayerBoundState;
  cap1x: number;
}

/** The deals in the portfolio, one page of programmes at a time, with each layer's participation bounds. */
export function OptimizerCandidatesTable({
  page,
  isPreviousPage,
  offset,
  pageSize,
  isFetching,
  error,
  onRetry,
  search,
  onSearch,
  onPage,
  bounds,
  onBoundChange,
  rowConflicts = {},
  keepInForceHedges = true,
}: OptimizerCandidatesTableProps) {
  const { fmtMoneyM } = useBookMoney();
  const glanceMoney = (value: number | null | undefined, digits: number) => moneyText(value, digits, fmtMoneyM);
  const [sort, setSort] = useState<TableSort | null>(null);
  const listed = listedLayers(page);
  const viewRows = useMemo<ListedRow[]>(() => {
    return listed.map((layer) => {
      const bound = displayedBound(layer, bounds[layer.layerKey], keepInForceHedges);
      return { layer, bound, cap1x: computeLayerCapital1xM(layer) };
    });
  }, [listed, bounds, keepInForceHedges]);
  const rows = useMemo(
    () =>
      sortBy(viewRows, sort, (row, column) => {
        const layer = row.layer;
        switch (column) {
          case 'layer':
            return `${layer.cedentName} ${shortLayerLabel(layer)}`;
          case 'limit':
            return layer.limit1xM;
          case 'xs':
            return layer.attachment1xM ?? null;
          case 'el':
            return layer.el1xM;
          case 'cap':
            return row.cap1x;
          case 'cur':
            return layer.currentShare;
          case 'min':
            return row.bound.minPct;
          case 'max':
            return row.bound.maxPct;
          case 'excl':
            return Boolean(row.bound.excluded);
          case 'lock':
            return row.bound.locked;
          default:
            return null;
        }
      }),
    [viewRows, sort],
  );
  const shown = page?.programmeIds.length ?? 0;
  const matched = page?.matchedProgrammes ?? 0;
  const firstShown = page?.offset ?? 0;
  const canPage = !!page && !isPreviousPage;
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));

  return (
    <>
      <div className="candidates-toolbar">
        <input
          type="search"
          aria-label="Search deals"
          placeholder="Search cedent, programme, broker or id"
          maxLength={MAX_SEARCH_LENGTH}
          value={search}
          onChange={(e) => onSearch(e.target.value)}
        />
        <span className="candidates-range" aria-live="polite">
          {!page
            ? error
              ? 'Deals could not be loaded'
              : 'Loading deals…'
            : matched === 0
              ? 'No programmes'
              : shown === 0
                ? `No programmes on this page · ${fmtInt(matched)} in total`
                : `Programmes ${fmtInt(firstShown + 1)}–${fmtInt(firstShown + shown)} of ${fmtInt(matched)} · ${fmtInt(page.layers.length)} ${page.layers.length === 1 ? 'layer' : 'layers'}`}
          {isFetching && page ? ' · updating…' : ''}
        </span>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => onPage(Math.max(0, offset - pageSize))}
          disabled={!canPage || offset === 0}
        >
          Previous
        </button>
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => onPage(offset + pageSize)}
          disabled={!canPage || offset + pageSize >= matched}
        >
          Next
        </button>
      </div>

      {error && (
        <div className="error-banner candidates-error">
          <span>{error.message}</span>
          <button type="button" className="btn btn-ghost" onClick={onRetry}>
            Retry
          </button>
        </div>
      )}

      <div className="table-wrap">
        <table className="dense-table layer-bounds">
          <colgroup>
            <col style={{ width: '28%' }} />
            <col style={{ width: '9%' }} />
            <col style={{ width: '9%' }} />
            <col style={{ width: '9%' }} />
            <col style={{ width: '9%' }} />
            <col style={{ width: '8%' }} />
            <col style={{ width: '8%' }} />
            <col style={{ width: '8%' }} />
            <col style={{ width: '6%' }} />
            <col style={{ width: '6%' }} />
          </colgroup>
          <thead>
            <tr>
              <SortableTh column="layer" sort={sort} onSort={onSort}>
                Layer
              </SortableTh>
              <SortableTh column="limit" sort={sort} onSort={onSort} className="num" title="Limit at 100% share">
                Lim
              </SortableTh>
              <SortableTh column="xs" sort={sort} onSort={onSort} className="num" title="Retention (attachment)">
                xs
              </SortableTh>
              <SortableTh column="el" sort={sort} onSort={onSort} className="num" title="Expected loss at 100% share">
                EL
              </SortableTh>
              <SortableTh column="cap" sort={sort} onSort={onSort} className="num" title="Capital at 100% share">
                Cap
              </SortableTh>
              <SortableTh column="cur" sort={sort} onSort={onSort} className="num">
                Cur
              </SortableTh>
              <SortableTh column="min" sort={sort} onSort={onSort} className="num">
                Min
              </SortableTh>
              <SortableTh column="max" sort={sort} onSort={onSort} className="num">
                Max
              </SortableTh>
              <SortableTh column="excl" sort={sort} onSort={onSort} className="num" title="Exclude layer from optimizer">
                Excl
              </SortableTh>
              <SortableTh column="lock" sort={sort} onSort={onSort} className="num">
                Lock
              </SortableTh>
            </tr>
          </thead>
          <tbody>
            {page && rows.length === 0 && (
              <tr>
                <td colSpan={COLUMN_COUNT} className="empty-cell">
                  {emptyMessage(page)}
                </td>
              </tr>
            )}
            {rows.map(({ layer: l, bound: b, cap1x }) => {
              const cur = clampSharePct(l.currentShare * 100);
              const conflict = rowConflicts[l.layerKey];
              const rowClasses = [
                isOffRiskStatus(l.status) ? 'row-off-risk' : '',
                conflict ? (conflict.severity === 'ERROR' ? 'row-conflict-error' : 'row-conflict-warn') : '',
              ]
                .filter(Boolean)
                .join(' ');
              const label = shortLayerLabel(l);
              const heldTitle = b.locked
                ? 'Locked at its current line. Unlock it to change the size.'
                : undefined;
              return (
                <tr
                  key={l.layerKey}
                  className={rowClasses || undefined}
                  data-conflict={conflict ? conflict.severity : undefined}
                  data-in-force-hedge={isInForceHedgeLayer(l) ? 'true' : undefined}
                  title={conflict ? conflict.reasons.join(' ') : heldTitle}
                >
                  <td className="deal-cell">
                    <div className="deal-name">
                      <span className="layer-name-text">
                        <span>{l.cedentName}</span>
                        <span> · {label}</span>
                      </span>
                      <LayerStatusBadge status={l.status} direction={l.direction} />
                    </div>
                    {conflict && (
                      <div className={`conflict-pill ${conflict.severity === 'ERROR' ? 'error' : 'warning'}`} role="status">
                        {conflict.badge}
                      </div>
                    )}
                  </td>
                  <td className="num">{glanceMoney(l.limit1xM, l.limit1xM >= 10 ? 0 : 1)}</td>
                  <td className="num">{glanceMoney(l.attachment1xM, (l.attachment1xM ?? 0) >= 10 ? 0 : 1)}</td>
                  <td
                    className="num"
                    title={l.noLossData || l.el1xM == null ? 'No loss file. Expected loss is unknown, not zero.' : undefined}
                  >
                    {l.noLossData || l.el1xM == null ? 'unknown' : glanceMoney(l.el1xM, Math.abs(l.el1xM) >= 10 ? 1 : 2)}
                  </td>
                  <td className="num">{glanceMoney(cap1x, cap1x >= 10 ? 0 : 1)}</td>
                  <td className="num">{fmtRatioPct(l.currentShare, 0)}</td>
                  <td className="num">
                    <input
                      type="number"
                      aria-label={`Minimum share % for ${l.cedentName} ${l.layerName}`}
                      min={0}
                      max={100}
                      step="any"
                      disabled={b.locked || b.excluded}
                      value={b.minPct}
                      title={heldTitle}
                      onChange={(e) =>
                        onBoundChange(l.layerKey, {
                          ...b,
                          minPct: clampSharePct(Number(e.target.value)),
                        })
                      }
                      onBlur={() => onBoundChange(l.layerKey, normalizeLayerBound(b, 'min'))}
                      className={`bound-input${b.minPct > 0 ? ' raised' : ''}`}
                    />
                  </td>
                  <td className="num">
                    <input
                      type="number"
                      aria-label={`Maximum share % for ${l.cedentName} ${l.layerName}`}
                      min={0}
                      max={100}
                      step="any"
                      disabled={b.locked || b.excluded}
                      value={b.maxPct}
                      title={heldTitle}
                      onChange={(e) =>
                        onBoundChange(l.layerKey, {
                          ...b,
                          maxPct: clampSharePct(Number(e.target.value)),
                        })
                      }
                      onBlur={() => onBoundChange(l.layerKey, normalizeLayerBound(b, 'max'))}
                      className="bound-input"
                    />
                  </td>
                  <td className="num">
                    <input
                      type="checkbox"
                      aria-label={`Exclude ${l.cedentName} ${l.layerName} from optimization`}
                      checked={Boolean(b.excluded)}
                      disabled={b.locked}
                      onChange={(e) =>
                        onBoundChange(l.layerKey, {
                          ...b,
                          excluded: e.target.checked,
                          minPct: e.target.checked ? 0 : b.minPct,
                          maxPct: e.target.checked ? 0 : b.maxPct,
                          locked: false,
                        })
                      }
                    />
                  </td>
                  <td className="num">
                    <input
                      type="checkbox"
                      aria-label={`Lock ${l.cedentName} ${l.layerName} at its current share`}
                      checked={b.locked}
                      disabled={b.excluded}
                      title={heldTitle}
                      onChange={(e) =>
                        onBoundChange(l.layerKey, {
                          ...b,
                          minPct: e.target.checked ? cur : b.minPct,
                          maxPct: e.target.checked ? cur : b.maxPct,
                          locked: e.target.checked,
                          sized: !e.target.checked,
                        })
                      }
                    />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
