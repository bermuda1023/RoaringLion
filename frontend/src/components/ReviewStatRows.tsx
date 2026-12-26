import { Fragment, useState } from 'react';
import type { NodeViewMetrics, RegionPerilContribution } from '../types/contracts';
import { fmtMoneyB, fmtMoneyM, fmtPct, fmtRatioPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { SortableTh } from './SortableTh';

export interface ReviewModelColumn {
  id: string;
  label: string;
  active: boolean;
  /** Optional per-node metrics for secondary/additional model views (falls back to row u/a for primary). */
  byNodeId?: Record<string, { elU: number | null; elA: number | null }>;
}

export interface ReviewStatRow {
  u: NodeViewMetrics;
  a: NodeViewMetrics;
  deltaPct: number;
  tvar250: number;
  layerCode: string;
}

export interface ContributionLine {
  regionPeril: string;
  elU: number | null;
  elA: number | null;
  shareA: number | null;
}

function RegionPerilTable({
  lines,
  fmtLoss,
}: {
  lines: ContributionLine[];
  fmtLoss: (value: number | null, digits: number) => string;
}) {
  const [sort, setSort] = useState<TableSort | null>(null);
  const sorted = sortBy(lines, sort, (line, column) => {
    if (column === 'peril') return line.regionPeril;
    if (column === 'elU') return line.elU;
    if (column === 'elA') return line.elA;
    if (column === 'delta') {
      return line.elU != null && line.elU > 0 && line.elA != null ? ((line.elA - line.elU) / line.elU) * 100 : null;
    }
    if (column === 'share') return line.shareA;
    return null;
  });
  return (
    <table className="review-contrib">
      <thead>
        <tr>
          <SortableTh column="peril" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>
            Region / peril
          </SortableTh>
          <SortableTh column="elU" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">
            EL U
          </SortableTh>
          <SortableTh column="elA" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">
            EL A
          </SortableTh>
          <SortableTh column="delta" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">
            Δ
          </SortableTh>
          <SortableTh column="share" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">
            Share of EL A
          </SortableTh>
        </tr>
      </thead>
      <tbody>
        {sorted.map((line) => {
          const delta = line.elU != null && line.elU > 0 && line.elA != null ? ((line.elA - line.elU) / line.elU) * 100 : null;
          return (
            <tr key={line.regionPeril} data-testid="region-peril-contrib">
              <td>{line.regionPeril}</td>
              <td className="num">{fmtLoss(line.elU, 3)}</td>
              <td className="num">{fmtLoss(line.elA, 3)}</td>
              <td className="num">{fmtPct(delta, 1, { signed: true })}</td>
              <td className="num">{fmtRatioPct(line.shareA, 1)}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** Lines to expand. One contributor, or none, stays a plain row. */
export function contributionLines(
  unadj: readonly RegionPerilContribution[] | undefined,
  adj: readonly RegionPerilContribution[] | undefined,
): ContributionLine[] {
  const byKey = new Map<string, ContributionLine>();
  for (const row of unadj ?? []) {
    if (!(row.el > 0) || !row.regionPeril) continue;
    byKey.set(row.regionPeril, { regionPeril: row.regionPeril, elU: row.el, elA: null, shareA: null });
  }
  for (const row of adj ?? []) {
    if (!(row.el > 0) || !row.regionPeril) continue;
    const prev = byKey.get(row.regionPeril);
    byKey.set(row.regionPeril, {
      regionPeril: row.regionPeril,
      elU: prev?.elU ?? null,
      elA: row.el,
      shareA: row.share,
    });
  }
  if (byKey.size < 2) return [];
  return [...byKey.values()].sort(
    (a, b) => (b.elA ?? b.elU ?? 0) - (a.elA ?? a.elU ?? 0) || a.regionPeril.localeCompare(b.regionPeril),
  );
}

function lossFmt(nodeType: string) {
  return nodeType === 'INDUSTRY_INDEX_SOURCE' ? fmtMoneyB : fmtMoneyM;
}

export function ReviewStatRows({
  rows,
  selectedNodeId,
  onSelect,
  emptyMessage,
  modelColumns,
}: {
  rows: readonly ReviewStatRow[];
  selectedNodeId: string | null;
  onSelect: (nodeId: string) => void;
  emptyMessage: string;
  modelColumns?: readonly ReviewModelColumn[];
}) {
  const [openIds, setOpenIds] = useState<ReadonlySet<string>>(() => new Set());
  const cols: readonly ReviewModelColumn[] =
    modelColumns && modelColumns.length > 0
      ? modelColumns
      : [{ id: 'primary', label: 'Model', active: true }];
  const totalColSpan = 2 + cols.length * 2;

  if (rows.length === 0) {
    return (
      <tr>
        <td colSpan={totalColSpan} style={{ color: 'var(--text-muted)' }}>{emptyMessage}</td>
      </tr>
    );
  }

  return (
    <>
      {rows.map(({ u, a, layerCode }) => {
        const fmtLoss = lossFmt(u.nodeType);
        const lines = contributionLines(u.contributions, a.contributions);
        const open = lines.length > 1 && openIds.has(u.nodeId);
        return (
          <Fragment key={u.nodeId}>
            <tr
              data-testid="node-stat-row"
              data-node-type={u.nodeType}
              onClick={() => onSelect(u.nodeId)}
              style={{ cursor: 'pointer' }}
            >
              <td
                style={{
                  fontWeight: u.nodeId === selectedNodeId ? 700 : 400,
                  minWidth: 240,
                  paddingRight: 16,
                }}
              >
                <span className="review-node-label" style={{ display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                  {lines.length > 1 ? (
                    <button
                      type="button"
                      className="review-contrib-toggle"
                      aria-expanded={open}
                      aria-label={`Region and peril contributions for ${u.nodeLabel}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        setOpenIds((current) => {
                          const next = new Set(current);
                          if (next.has(u.nodeId)) next.delete(u.nodeId);
                          else next.add(u.nodeId);
                          return next;
                        });
                      }}
                    />
                  ) : null}
                  {layerCode ? <span className="layer-code-pill">{layerCode}</span> : null}
                  <span>{u.nodeLabel}</span>
                </span>
              </td>
              <td style={{ color: 'var(--text-muted)', whiteSpace: 'nowrap' }}>{u.nodeType}</td>
              {cols.map((mc, idx) => {
                const isPrimary = idx === 0;
                const lookup = mc.byNodeId?.[u.nodeId];
                const elU = isPrimary ? u.el : (lookup?.elU ?? null);
                const elA = isPrimary ? a.el : (lookup?.elA ?? null);
                const mutedStyle = mc.active ? undefined : { color: 'var(--text-muted)', opacity: 0.5 };
                return (
                  <Fragment key={mc.id}>
                    <td className="num" style={mutedStyle}>
                      {mc.active && elU != null ? fmtLoss(elU, 3) : '—'}
                    </td>
                    <td className="num" style={{ fontWeight: mc.active ? 600 : 400, ...(mutedStyle ?? {}) }}>
                      {mc.active && elA != null ? fmtLoss(elA, 3) : '—'}
                    </td>
                  </Fragment>
                );
              })}
            </tr>
            {open ? (
              <tr className="review-contrib-row" data-testid={`region-peril-breakdown-${u.nodeId}`}>
                <td colSpan={totalColSpan}>
                  <RegionPerilTable lines={lines} fmtLoss={fmtLoss} />
                </td>
              </tr>
            ) : null}
          </Fragment>
        );
      })}
    </>
  );
}
