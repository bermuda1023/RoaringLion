import { Fragment, useState } from 'react';
import type { NodeViewMetrics, RegionPerilContribution } from '../types/contracts';
import { fmtMoneyB, fmtMoneyM, fmtPct, fmtRatioPct } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { SortableTh } from './SortableTh';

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
}: {
  rows: readonly ReviewStatRow[];
  selectedNodeId: string | null;
  onSelect: (nodeId: string) => void;
  emptyMessage: string;
}) {
  const [openIds, setOpenIds] = useState<ReadonlySet<string>>(() => new Set());

  if (rows.length === 0) {
    return (
      <tr>
        <td colSpan={9} style={{ color: 'var(--text-muted)' }}>{emptyMessage}</td>
      </tr>
    );
  }

  return (
    <>
      {rows.map(({ u, a, deltaPct, tvar250, layerCode }) => {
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
              <td style={{ fontWeight: u.nodeId === selectedNodeId ? 700 : 400 }}>
                <span className="review-node-label">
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
                  {u.nodeLabel}
                </span>
              </td>
              <td style={{ color: 'var(--text-muted)' }}>{u.nodeType}</td>
              <td className="num">{fmtLoss(u.el, 3)}</td>
              <td className="num" style={{ fontWeight: 600 }}>{fmtLoss(a.el, 3)}</td>
              <td className="num" style={{ color: deltaPct > 0 ? 'var(--warning)' : 'var(--text-muted)' }}>
                {fmtPct(deltaPct, 1, { signed: true })}
              </td>
              <td className="num">{fmtLoss(a.sd, 3)}</td>
              <td className="num">{fmtMoneyM(a.expectedRip, 3)}</td>
              <td className="num">{fmtLoss(tvar250, 2)}</td>
              <td className="num">{fmtRatioPct(a.elr, 1)}</td>
            </tr>
            {open ? (
              <tr className="review-contrib-row" data-testid={`region-peril-breakdown-${u.nodeId}`}>
                <td colSpan={9}>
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
