import { Fragment, useEffect, useMemo, useRef, useState } from 'react';
import type { BusinessPlanSummary } from '../types/businessPlanning';
import type { PortfolioSnapshotLayer, PortfolioSnapshotProgramme } from '../types/contracts';
import { SortableTh } from './SortableTh';
import { fmtMoneyM, fmtRatioPct, moneyIn } from '../utils/format';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import {
  includedLayerIds,
  normalizeSelection,
  programmeDiffers,
  selectionFromScope,
  type BookSource,
  type PortfolioScopeState,
} from '../utils/portfolioScope';

export interface PortfolioScopeModalProps {
  open: boolean;
  programmes: PortfolioSnapshotProgramme[];
  plans: BusinessPlanSummary[];
  initial: PortfolioScopeState;
  planStatus?: string;
  planName?: string | null;
  loading?: boolean;
  onLookup: (lookup: { bookSource: BookSource; plannedPortfolioId: string | null; asOfDate: string }) => void;
  onApply: (next: PortfolioScopeState) => void;
  onClose: () => void;
  /** Currency of a programme in the list. The snapshot itself does not carry one. */
  currencyOf?: (programmeId: string) => string | undefined;
}

type KindFilter = 'ALL' | 'UNL' | 'INWARDS_RETRO' | 'ILW';
type StatusFilter = 'ALL' | 'INCLUDED' | 'EXCLUDED';

function kindLabel(kind: string): string {
  if (kind === 'INWARDS_RETRO') return 'Inwards Retro';
  if (kind === 'ILW') return 'ILW';
  return 'UNL';
}

function layerTerms(layer: PortfolioSnapshotLayer, currency: string | undefined): string {
  const { fmtMoneyM } = moneyIn(currency);
  if (layer.nodeType === 'ILW_OPTION') {
    return `${fmtMoneyM(layer.limit, 1)} @ ${moneyIn().fmtMoneyB(layer.trigger ?? layer.attachment, 1)}`;
  }
  if (layer.attachment == null) return fmtMoneyM(layer.limit, 1);
  return `${fmtMoneyM(layer.limit, 1)} xs ${fmtMoneyM(layer.attachment, 1)}`;
}

function sumKnown(values: Array<number | null | undefined>): number | null {
  const present = values.filter((value): value is number => value != null && Number.isFinite(value));
  if (!present.length) return null;
  return present.reduce((sum, value) => sum + value, 0);
}

function shareTitle(
  programme: PortfolioSnapshotProgramme,
  kind: 'limit' | 'premium',
  currency: string | undefined,
): string {
  const { fmtMoneyM } = moneyIn(currency);
  const basis = programme.shareBasisLabel || 'Our share';
  const hundred = kind === 'limit'
    ? sumKnown(programme.layers.map((layer) => layer.limit)) ?? programme.limit
    : sumKnown(programme.layers.map((layer) => layer.premium));
  const noun = kind === 'limit' ? '100% limit' : '100% premium';
  const money = hundred == null ? 'not stored' : fmtMoneyM(hundred, 1);
  if (programme.ourShare == null) return `${basis}. ${noun} ${money}.`;
  return `${noun} ${money} × ${fmtRatioPct(programme.ourShare, 1)} ${basis}.`;
}

function layerShareTitle(
  layer: PortfolioSnapshotLayer,
  kind: 'limit' | 'premium',
  currency: string | undefined,
): string {
  const { fmtMoneyM } = moneyIn(currency);
  const basis = layer.shareBasisLabel || 'Our share';
  const hundred = kind === 'limit' ? layer.limit : layer.premium;
  const noun = kind === 'limit' ? '100% limit' : '100% premium';
  const money = hundred == null ? 'not stored' : fmtMoneyM(hundred, 1);
  const structure = layerTerms(layer, currency);
  if (layer.ourShare == null) return `${structure}. ${basis}. ${noun} ${money}.`;
  return `${structure}. ${noun} ${money} × ${fmtRatioPct(layer.ourShare, 1)} ${basis}.`;
}

function TriBox({
  checked,
  indeterminate,
  label,
  onChange,
}: {
  checked: boolean;
  indeterminate: boolean;
  label: string;
  onChange: () => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate && !checked;
  }, [indeterminate, checked]);
  return (
    <input
      ref={ref}
      type="checkbox"
      checked={checked}
      aria-label={label}
      onChange={onChange}
    />
  );
}

export function PortfolioScopeModal({
  open,
  programmes,
  plans,
  initial,
  planStatus,
  planName,
  loading,
  onLookup,
  onApply,
  onClose,
  currencyOf,
}: PortfolioScopeModalProps) {
  const [draft, setDraft] = useState(initial);
  const [search, setSearch] = useState('');
  const [office, setOffice] = useState('ALL');
  const [underwriter, setUnderwriter] = useState('ALL');
  const [peril, setPeril] = useState('ALL');
  const [kind, setKind] = useState<KindFilter>('ALL');
  const [status, setStatus] = useState<StatusFilter>('ALL');
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [scopeSort, setScopeSort] = useState<TableSort | null>(null);
  const wasOpen = useRef(false);

  useEffect(() => {
    if (open && !wasOpen.current) {
      setDraft(initial);
      setSearch('');
      setOffice('ALL');
      setUnderwriter('ALL');
      setPeril('ALL');
      setKind('ALL');
      setStatus('ALL');
      setExpanded(new Set());
      setScopeSort(null);
      onLookup({
        bookSource: initial.bookSource,
        plannedPortfolioId: initial.plannedPortfolioId,
        asOfDate: initial.asOfDate,
      });
    }
    wasOpen.current = open;
  }, [open, initial, onLookup]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const offices = useMemo(
    () => [...new Set(programmes.map((row) => row.office).filter(Boolean))].sort(),
    [programmes],
  );
  const underwriters = useMemo(
    () => [...new Set(programmes.map((row) => row.underwriter).filter(Boolean))].sort(),
    [programmes],
  );
  const perils = useMemo(() => {
    const found: string[] = [];
    for (const row of programmes) {
      for (const item of row.regionPerils) {
        if (item && !found.includes(item)) found.push(item);
      }
    }
    return found.sort();
  }, [programmes]);

  const filtered = useMemo(() => {
    const term = search.trim().toLowerCase();
    return programmes.filter((row) => {
      if (office !== 'ALL' && row.office !== office) return false;
      if (underwriter !== 'ALL' && row.underwriter !== underwriter) return false;
      if (peril !== 'ALL' && !row.regionPerils.includes(peril)) return false;
      if (kind !== 'ALL' && row.dealKind !== kind) return false;
      const on = includedLayerIds(row, draft).length > 0;
      if (status === 'INCLUDED' && !on) return false;
      if (status === 'EXCLUDED' && on) return false;
      if (!term) return true;
      const hay = `${row.uniqueCode} ${row.programmeId} ${row.cedentName} ${row.programmeName}`.toLowerCase();
      return hay.includes(term);
    });
  }, [programmes, search, office, underwriter, peril, kind, status, draft]);

  const sorted = useMemo(
    () => sortBy(filtered, scopeSort, (row, column) => {
      const onIds = includedLayerIds(row, draft);
      if (column === 'include') return onIds.length;
      if (column === 'programme') return row.uniqueCode || row.cedentName;
      if (column === 'type') return row.dealKind;
      if (column === 'office') return row.office;
      if (column === 'underwriter') return row.underwriter;
      if (column === 'perils') return row.regionPerils.join(', ');
      if (column === 'ourLimit') return row.ourLimit;
      if (column === 'ourPremium') return row.ourPremium;
      if (column === 'layers') return row.layers.length;
      return null;
    }),
    [filtered, scopeSort, draft],
  );

  if (!open) return null;

  const setBook = (bookSource: BookSource, plannedPortfolioId: string | null) => {
    const next = { ...draft, bookSource, plannedPortfolioId: bookSource === 'PLANNED' ? plannedPortfolioId : null };
    setDraft(next);
    onLookup({ bookSource, plannedPortfolioId: next.plannedPortfolioId, asOfDate: next.asOfDate });
  };

  const setDate = (asOfDate: string) => {
    const next = { ...draft, asOfDate };
    setDraft(next);
    onLookup({ bookSource: next.bookSource, plannedPortfolioId: next.plannedPortfolioId, asOfDate });
  };

  const writeSelection = (chosen: Map<string, Set<string>>) => {
    setDraft(
      normalizeSelection(programmes, chosen, {
        bookSource: draft.bookSource,
        plannedPortfolioId: draft.plannedPortfolioId,
        asOfDate: draft.asOfDate,
      }),
    );
  };

  const setProgramme = (programme: PortfolioSnapshotProgramme, on: boolean) => {
    const chosen = selectionFromScope(programmes, draft);
    const ids = programme.layers.map((layer) => layer.nodeId);
    chosen.set(programme.programmeId, new Set(on ? (ids.length ? ids : ['']) : []));
    writeSelection(chosen);
  };

  const setLayer = (programme: PortfolioSnapshotProgramme, nodeId: string, on: boolean) => {
    const chosen = selectionFromScope(programmes, draft);
    const current = new Set(chosen.get(programme.programmeId) ?? []);
    if (on) current.add(nodeId);
    else current.delete(nodeId);
    chosen.set(programme.programmeId, current);
    writeSelection(chosen);
  };

  const setFiltered = (on: boolean) => {
    const chosen = selectionFromScope(programmes, draft);
    for (const programme of filtered) {
      const ids = programme.layers.map((layer) => layer.nodeId);
      chosen.set(programme.programmeId, new Set(on ? (ids.length ? ids : ['']) : []));
    }
    writeSelection(chosen);
  };

  const reset = () => {
    setDraft({
      ...draft,
      includeProgrammeIds: [],
      excludeProgrammeIds: [],
      includeLayerIds: [],
      excludeLayerIds: [],
    });
  };

  const includedCount = programmes.filter((row) => includedLayerIds(row, draft).length > 0).length;
  const overrideCount = programmes.filter((row) => programmeDiffers(row, draft)).length;

  return (
    <div
      role="presentation"
      onClick={onClose}
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 40,
        background: 'rgba(12, 35, 64, 0.35)',
        display: 'flex',
        justifyContent: 'flex-end',
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="portfolio-scope-title"
        data-testid="portfolio-scope-drawer"
        onClick={(event) => event.stopPropagation()}
        style={{
          width: 'min(960px, 100vw)',
          height: '100%',
          background: 'var(--surface, #fff)',
          color: 'var(--text, #142033)',
          boxShadow: '-8px 0 24px rgba(12, 35, 64, 0.18)',
          display: 'flex',
          flexDirection: 'column',
          padding: 16,
          gap: 10,
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
          <div>
            <div id="portfolio-scope-title" style={{ fontSize: 16, fontWeight: 650 }}>
              Portfolio scope
            </div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              {includedCount} of {programmes.length} programmes included
              {overrideCount > 0 ? ` · ${overrideCount} override${overrideCount === 1 ? '' : 's'}` : ''}
              {loading ? ' · loading' : ''}
            </div>
          </div>
          <button type="button" className="btn secondary" onClick={onClose}>
            Close
          </button>
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'end' }}>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Target book
            <select
              data-testid="portfolio-scope-book"
              value={draft.bookSource === 'PLANNED' ? draft.plannedPortfolioId ?? '' : ''}
              onChange={(event) => {
                const value = event.target.value;
                if (!value) setBook('CURRENT', null);
                else setBook('PLANNED', value);
              }}
              style={{ display: 'block', marginTop: 3, minWidth: 220 }}
            >
              <option value="">Current book</option>
              {plans.map((plan) => (
                <option key={plan.planId} value={plan.planId}>
                  {plan.name}
                </option>
              ))}
            </select>
          </label>
          {draft.bookSource === 'CURRENT' && (
            <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Snapshot as-of date
              <input
                type="date"
                value={draft.asOfDate}
                onChange={(event) => setDate(event.target.value)}
                style={{ display: 'block', marginTop: 3 }}
              />
            </label>
          )}
          <button type="button" className="btn secondary" onClick={reset}>
            Reset to Defaults
          </button>
          <button type="button" className="btn" data-testid="portfolio-scope-apply" onClick={() => onApply(draft)}>
            Apply
          </button>
        </div>
        {draft.bookSource === 'PLANNED' && planStatus === 'missing' && (
          <div style={{ fontSize: 12, color: 'var(--danger, #9b2c2c)' }}>
            This planned portfolio is no longer available. The rollup prices an empty book until another plan is chosen.
          </div>
        )}
        {draft.bookSource === 'PLANNED' && planStatus === 'ok' && planName && (
          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
            Projected book from {planName}. Dropped deals stay out. New deals from the plan are included when their type is on by default.
          </div>
        )}

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'end' }}>
          <label style={{ fontSize: 11, color: 'var(--text-muted)', flex: '1 1 180px' }}>
            Search
            <input
              value={search}
              placeholder="Code or cedent"
              onChange={(event) => setSearch(event.target.value)}
              style={{ display: 'block', width: '100%', marginTop: 3 }}
            />
          </label>
          <FilterSelect label="Office" value={office} onChange={setOffice} options={offices} />
          <FilterSelect label="Underwriter" value={underwriter} onChange={setUnderwriter} options={underwriters} />
          <FilterSelect label="Region / peril" value={peril} onChange={setPeril} options={perils} />
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Type
            <select value={kind} onChange={(event) => setKind(event.target.value as KindFilter)} style={{ display: 'block', marginTop: 3 }}>
              <option value="ALL">All</option>
              <option value="UNL">UNL</option>
              <option value="INWARDS_RETRO">Inwards Retro</option>
              <option value="ILW">ILW</option>
            </select>
          </label>
          <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            Status
            <select value={status} onChange={(event) => setStatus(event.target.value as StatusFilter)} style={{ display: 'block', marginTop: 3 }}>
              <option value="ALL">All</option>
              <option value="INCLUDED">Included</option>
              <option value="EXCLUDED">Excluded</option>
            </select>
          </label>
          <button type="button" className="btn secondary" onClick={() => setFiltered(true)}>
            Include filtered
          </button>
          <button type="button" className="btn secondary" onClick={() => setFiltered(false)}>
            Exclude filtered
          </button>
        </div>

        <div style={{ overflow: 'auto', flex: 1, border: '1px solid var(--border, #d5dbe3)', borderRadius: 6 }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
            <thead>
              <tr style={{ textAlign: 'left', color: 'var(--text-muted)', position: 'sticky', top: 0, background: 'var(--surface, #fff)' }}>
                <SortableTh column="expand" sort={scopeSort} onSort={() => undefined} sortable={false} resizable={false} style={{ padding: 6 }}>{''}</SortableTh>
                <SortableTh column="include" sort={scopeSort} onSort={() => undefined} sortable={false} resizable={false} style={{ padding: 6 }}>{''}</SortableTh>
                <SortableTh column="programme" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Programme</SortableTh>
                <SortableTh column="type" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Type</SortableTh>
                <SortableTh column="office" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Office</SortableTh>
                <SortableTh column="underwriter" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Underwriter</SortableTh>
                <SortableTh column="perils" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Perils</SortableTh>
                <SortableTh column="ourLimit" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} className="num" style={{ padding: 6 }} title="Our limit in millions, in each programme's own currency. Layer 100% limit times our share, summed.">
                  Our Limit
                </SortableTh>
                <SortableTh column="ourPremium" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} className="num" style={{ padding: 6 }} title="Our premium in millions, in each programme's own currency. Layer 100% deposit premium times the same share, summed.">
                  Our Premium
                </SortableTh>
                <SortableTh column="layers" sort={scopeSort} onSort={(column) => setScopeSort((current) => toggleSort(current, column))} style={{ padding: 6 }}>Layers</SortableTh>
              </tr>
            </thead>
            <tbody>
              {sorted.map((programme) => {
                const onIds = includedLayerIds(programme, draft);
                const total = programme.layers.length;
                const allOn = total === 0 ? onIds.length > 0 : onIds.length === total;
                const someOn = onIds.length > 0 && !allOn;
                const openRow = expanded.has(programme.programmeId);
                return (
                  <Fragment key={programme.programmeId}>
                    <tr style={{ borderTop: '1px solid var(--border, #e4e8ee)' }}>
                      <td style={{ padding: 6 }}>
                        <button
                          type="button"
                          aria-label={openRow ? 'Collapse layers' : 'Expand layers'}
                          onClick={() =>
                            setExpanded((current) => {
                              const next = new Set(current);
                              if (next.has(programme.programmeId)) next.delete(programme.programmeId);
                              else next.add(programme.programmeId);
                              return next;
                            })
                          }
                          style={{ border: 0, background: 'transparent', cursor: 'pointer', width: 22 }}
                        >
                          {openRow ? '▾' : '▸'}
                        </button>
                      </td>
                      <td style={{ padding: 6 }}>
                        <TriBox
                          checked={allOn}
                          indeterminate={someOn}
                          label={`Include ${programme.uniqueCode}`}
                          onChange={() => setProgramme(programme, !allOn)}
                        />
                      </td>
                      <td style={{ padding: 6 }}>
                        <span className="mono">{programme.uniqueCode}</span>
                        <div style={{ color: 'var(--text-muted)' }}>{programme.cedentName}</div>
                      </td>
                      <td style={{ padding: 6 }}>
                        <span
                          style={{
                            fontSize: 10,
                            fontWeight: 650,
                            letterSpacing: 0.2,
                            padding: '2px 6px',
                            borderRadius: 999,
                            background: 'var(--surface-2, #f3f5f8)',
                            border: '1px solid var(--border, #d5dbe3)',
                          }}
                        >
                          {kindLabel(programme.dealKind)}
                        </span>
                        {programmeDiffers(programme, draft) && (
                          <span style={{ marginLeft: 6, fontSize: 10, color: 'var(--text-muted)' }}>override</span>
                        )}
                      </td>
                      <td style={{ padding: 6 }}>{programme.office || '—'}</td>
                      <td style={{ padding: 6 }}>{programme.underwriter || '—'}</td>
                      <td style={{ padding: 6 }}>{programme.regionPerils.join(', ') || '—'}</td>
                      <td style={{ padding: 6, textAlign: 'right' }} title={shareTitle(programme, 'limit', currencyOf?.(programme.programmeId))}>
                        {fmtMoneyM(programme.ourLimit, 1, { currency: currencyOf?.(programme.programmeId) })}
                      </td>
                      <td style={{ padding: 6, textAlign: 'right' }} title={shareTitle(programme, 'premium', currencyOf?.(programme.programmeId))}>
                        {fmtMoneyM(programme.ourPremium, 1, { currency: currencyOf?.(programme.programmeId) })}
                      </td>
                      <td style={{ padding: 6 }}>
                        {total === 0 ? (allOn ? '1/1' : '0/0') : `${onIds.length}/${total} layers`}
                      </td>
                    </tr>
                    {openRow &&
                      programme.layers.map((layer) => {
                        const on = onIds.includes(layer.nodeId);
                        return (
                          <tr key={`${programme.programmeId}-${layer.nodeId}`} style={{ background: 'var(--surface-2, #f7f8fa)' }}>
                            <td />
                            <td style={{ padding: '4px 6px' }}>
                              <TriBox
                                checked={on}
                                indeterminate={false}
                                label={`Include ${layer.label || layer.nodeId}`}
                                onChange={() => setLayer(programme, layer.nodeId, !on)}
                              />
                            </td>
                            <td style={{ padding: '4px 6px' }} colSpan={2}>
                              {layer.label || layer.layerCode || layer.nodeId}
                            </td>
                            <td style={{ padding: '4px 6px' }} colSpan={3} title={layerShareTitle(layer, 'limit', currencyOf?.(programme.programmeId))}>
                              {layerTerms(layer, currencyOf?.(programme.programmeId))}
                            </td>
                            <td style={{ padding: '4px 6px', textAlign: 'right' }} title={layerShareTitle(layer, 'limit', currencyOf?.(programme.programmeId))}>
                              {fmtMoneyM(layer.ourLimit, 1, { currency: currencyOf?.(programme.programmeId) })}
                            </td>
                            <td style={{ padding: '4px 6px', textAlign: 'right' }} title={layerShareTitle(layer, 'premium', currencyOf?.(programme.programmeId))}>
                              {fmtMoneyM(layer.ourPremium, 1, { currency: currencyOf?.(programme.programmeId) })}
                            </td>
                            <td style={{ padding: '4px 6px', color: 'var(--text-muted)', fontSize: 10 }} title={layerShareTitle(layer, 'limit', currencyOf?.(programme.programmeId))}>
                              {layer.ourShare == null ? '—' : `${fmtRatioPct(layer.ourShare, 1)} ${layer.shareBasisLabel || 'share'}`}
                            </td>
                          </tr>
                        );
                      })}
                  </Fragment>
                );
              })}
              {sorted.length === 0 && (
                <tr>
                  <td colSpan={10} style={{ padding: 16, color: 'var(--text-muted)' }}>
                    {loading ? 'Loading programmes…' : 'No programmes match these filters.'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function FilterSelect({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: string[];
}) {
  return (
    <label style={{ fontSize: 11, color: 'var(--text-muted)' }}>
      {label}
      <select value={value} onChange={(event) => onChange(event.target.value)} style={{ display: 'block', marginTop: 3, maxWidth: 160 }}>
        <option value="ALL">All</option>
        {options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    </label>
  );
}
