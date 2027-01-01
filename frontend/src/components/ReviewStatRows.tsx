import { Fragment, useState } from 'react';
import type { NodeViewMetrics, RegionPerilContribution } from '../types/contracts';
import { fmtPct, fmtRatioPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import { SortableTh } from './SortableTh';

export interface ReviewModelColumn {
  id: string;
  label: string;
  active: boolean;
  /** Real Rust DAG per-node metrics & region-peril contributions for additional model views. */
  byNodeId?: Record<
    string,
    {
      elU: number | null;
      elA: number | null;
      contributionsU?: readonly RegionPerilContribution[];
      contributionsA?: readonly RegionPerilContribution[];
    }
  >;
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
  modelColumns,
  nodeId,
}: {
  lines: ContributionLine[];
  fmtLoss: (value: number | null, digits: number) => string;
  modelColumns?: readonly ReviewModelColumn[];
  nodeId?: string;
}) {
  const [sort, setSort] = useState<TableSort | null>(null);
  const activeModels = (modelColumns ?? []).filter((m) => m.active);
  const multiModel = activeModels.length > 1 && Boolean(nodeId);

  // Merge all region-peril keys across primary + any additional active models
  const extraByModel = activeModels.slice(1).map((m) => {
    const nodeData = nodeId ? m.byNodeId?.[nodeId] : undefined;
    const uMap = new Map<string, number>();
    const aMap = new Map<string, number>();
    for (const r of nodeData?.contributionsU ?? []) {
      if (r.regionPeril && r.el > 0) uMap.set(r.regionPeril, r.el);
    }
    for (const r of nodeData?.contributionsA ?? []) {
      if (r.regionPeril && r.el > 0) aMap.set(r.regionPeril, r.el);
    }
    return { id: m.id, label: m.label, uMap, aMap };
  });

  const mergedLines: ContributionLine[] = (() => {
    if (!multiModel) return lines;
    const byKey = new Map<string, ContributionLine>(lines.map((l) => [l.regionPeril, l]));
    for (const em of extraByModel) {
      for (const rp of new Set([...em.uMap.keys(), ...em.aMap.keys()])) {
        if (!byKey.has(rp)) {
          byKey.set(rp, { regionPeril: rp, elU: null, elA: null, shareA: null });
        }
      }
    }
    return [...byKey.values()];
  })();

  const sorted = sortBy(mergedLines, sort, (line, column) => {
    if (column === 'peril') return line.regionPeril;
    if (column === 'elU') return line.elU;
    if (column === 'elA') return line.elA;
    if (column === 'delta') {
      return line.elU != null && line.elU > 0 && line.elA != null ? ((line.elA - line.elU) / line.elU) * 100 : null;
    }
    if (column === 'share') return line.shareA;
    return null;
  });

  if (multiModel) {
    return (
      <table className="review-contrib">
        <thead>
          <tr>
            <SortableTh column="peril" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} rowSpan={2} style={{ verticalAlign: 'bottom' }}>
              Region / peril
            </SortableTh>
            {activeModels.map((m) => (
              <th
                key={m.id}
                colSpan={2}
                style={{
                  textAlign: 'center',
                  borderBottom: '1px solid var(--border-strong)',
                  borderLeft: '1px solid var(--border)',
                }}
              >
                {m.label}
              </th>
            ))}
          </tr>
          <tr>
            <SortableTh column="elU" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num" style={{ borderLeft: '1px solid var(--border)' }}>
              EL U
            </SortableTh>
            <SortableTh column="elA" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))} className="num">
              EL A
            </SortableTh>
            {extraByModel.map((em) => (
              <Fragment key={em.id}>
                <th className="num" style={{ borderLeft: '1px solid var(--border)' }}>EL U</th>
                <th className="num">EL A</th>
              </Fragment>
            ))}
          </tr>
        </thead>
        <tbody>
          {sorted.map((line) => (
            <tr key={line.regionPeril} data-testid="region-peril-contrib">
              <td>{line.regionPeril}</td>
              <td className="num" style={{ borderLeft: '1px solid var(--border)' }}>{fmtLoss(line.elU, 3)}</td>
              <td className="num" style={{ fontWeight: 600 }}>{fmtLoss(line.elA, 3)}</td>
              {extraByModel.map((em) => (
                <Fragment key={em.id}>
                  <td className="num" style={{ borderLeft: '1px solid var(--border)' }}>
                    {fmtLoss(em.uMap.get(line.regionPeril) ?? null, 3)}
                  </td>
                  <td className="num" style={{ fontWeight: 600 }}>
                    {fmtLoss(em.aMap.get(line.regionPeril) ?? null, 3)}
                  </td>
                </Fragment>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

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

function collectPrimaryLines(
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
  return [...byKey.values()].sort(
    (a, b) => (b.elA ?? b.elU ?? 0) - (a.elA ?? a.elU ?? 0) || a.regionPeril.localeCompare(b.regionPeril),
  );
}

/** Lines to expand. One contributor, or none, stays a plain row. */
export function contributionLines(
  unadj: readonly RegionPerilContribution[] | undefined,
  adj: readonly RegionPerilContribution[] | undefined,
): ContributionLine[] {
  const lines = collectPrimaryLines(unadj, adj);
  return lines.length < 2 ? [] : lines;
}

function lossFmt(nodeType: string, currency: string | undefined) {
  // An industry index stays in its own currency (US dollars), whatever the deal is in.
  return nodeType === 'INDUSTRY_INDEX_SOURCE' ? moneyIn().fmtMoneyB : moneyIn(currency).fmtMoneyM;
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
        const fmtLoss = lossFmt(u.nodeType, u.currency);
        const primaryLines = collectPrimaryLines(u.contributions, a.contributions);
        const unionKeys = new Set(primaryLines.map((l) => l.regionPeril));
        for (const mc of cols.slice(1)) {
          if (!mc.active) continue;
          const nodeData = mc.byNodeId?.[u.nodeId];
          for (const c of nodeData?.contributionsU ?? []) {
            if (c.regionPeril && c.el > 0) unionKeys.add(c.regionPeril);
          }
          for (const c of nodeData?.contributionsA ?? []) {
            if (c.regionPeril && c.el > 0) unionKeys.add(c.regionPeril);
          }
        }
        const canExpand = unionKeys.size > 1;
        const open = canExpand && openIds.has(u.nodeId);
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
                  {canExpand ? (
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
                  <RegionPerilTable lines={primaryLines} fmtLoss={fmtLoss} modelColumns={cols} nodeId={u.nodeId} />
                </td>
              </tr>
            ) : null}
          </Fragment>
        );
      })}
    </>
  );
}
