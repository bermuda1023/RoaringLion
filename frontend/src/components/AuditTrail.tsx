import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { api, type AuditEvent } from '../api/client';
import { SortableTh } from './SortableTh';
import { toggleSort, type TableSort } from '../utils/tableSort';

const PAGE = 50;

const EVENT_TYPES = [
  'DEAL_BIND',
  'UNBIND',
  'AMEND',
  'STATUS_CHANGE',
  'RENEWAL',
  'DELETE',
  'DEAL_CREATE',
  'DEAL_EDIT',
  'LAYER_EDIT',
  'GRAPH_EDIT',
  'UPLIFT_EDIT',
  'RATE_CHANGE',
  'SETTINGS_CHANGE',
  'EXPOSURE_TREND',
  'EXPOSURE_LINKS',
  'SIM_SET_INGEST_YELT',
  'SIM_SET_INGEST_ELT',
  'SUBMISSION_INTAKE_CONFIRM',
  'CAT_RECIPE_BIND_LOCK',
  'PORTFOLIO_ROLLUP',
  'PORTFOLIO_COMPARE',
  'BURN_COST',
  'SHAPE_TIV',
  'DAG_EVAL',
  'EXPOSURE_LINEAGE',
  'EDM_GEO_ROLLUP',
];

function formatWhen(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso || '—';
  const clock = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Atlantic/Bermuda',
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(parsed);
  return `${clock} Bermuda`;
}

function changeText(value: unknown): string {
  if (value == null) return '—';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function AuditTrail({
  programmeId,
  heading = 'Audit trail',
}: {
  programmeId?: string | null;
  heading?: string;
}) {
  const [group, setGroup] = useState<'business' | 'routine'>('business');
  const [eventType, setEventType] = useState('');
  const [name, setName] = useState('');
  const [layerId, setLayerId] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [appliedName, setAppliedName] = useState('');
  const [sort, setSort] = useState<TableSort>({ column: 'createdAt', dir: 'desc' });
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ['audit', group, programmeId ?? '', eventType, appliedName, layerId, dateFrom, dateTo, sort.column, sort.dir, offset],
    queryFn: () =>
      api.searchAudit({
        group,
        programmeId: programmeId || undefined,
        eventType: eventType || undefined,
        name: appliedName || undefined,
        layerId: layerId || undefined,
        dateFrom: dateFrom || undefined,
        dateTo: dateTo || undefined,
        sort: sort.column,
        direction: sort.dir,
        limit: PAGE,
        offset,
      }),
  });

  const page = query.data;
  const total = page?.total ?? 0;
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + (page?.items.length ?? 0), total);

  const resetAnd = (apply: () => void) => {
    setOffset(0);
    setOpenId(null);
    apply();
  };

  return (
    <div className="card" data-testid="audit-trail">
      <div className="card-title">
        <span>{heading}</span>
        <span style={{ fontWeight: 400, color: 'var(--text-muted)' }}>
          {programmeId ? programmeId : 'All deals'}
        </span>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
        <button
          type="button"
          className={`tab ${group === 'business' ? 'active' : ''}`}
          data-testid="audit-group-business"
          onClick={() => resetAnd(() => setGroup('business'))}
        >
          Business events
        </button>
        <button
          type="button"
          className={`tab ${group === 'routine' ? 'active' : ''}`}
          data-testid="audit-group-routine"
          onClick={() => resetAnd(() => setGroup('routine'))}
        >
          Routine runs
        </button>
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: 12, alignItems: 'end' }}>
        <label style={{ fontSize: 12 }}>
          Event
          <select
            aria-label="Event type"
            value={eventType}
            onChange={(event) => resetAnd(() => setEventType(event.target.value))}
            style={{ display: 'block', marginTop: 4 }}
          >
            <option value="">Any</option>
            {EVENT_TYPES.map((type) => (
              <option key={type} value={type}>
                {type}
              </option>
            ))}
          </select>
        </label>
        <label style={{ fontSize: 12 }}>
          Name
          <input
            aria-label="Name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            onBlur={() => resetAnd(() => setAppliedName(name.trim()))}
            onKeyDown={(event) => {
              if (event.key === 'Enter') resetAnd(() => setAppliedName(name.trim()));
            }}
            style={{ display: 'block', marginTop: 4 }}
          />
        </label>
        <label style={{ fontSize: 12 }}>
          Layer
          <input
            aria-label="Layer"
            value={layerId}
            onChange={(event) => resetAnd(() => setLayerId(event.target.value.trim()))}
            style={{ display: 'block', marginTop: 4 }}
          />
        </label>
        <label style={{ fontSize: 12 }}>
          From
          <input
            aria-label="From date"
            type="date"
            value={dateFrom}
            onChange={(event) => resetAnd(() => setDateFrom(event.target.value))}
            style={{ display: 'block', marginTop: 4 }}
          />
        </label>
        <label style={{ fontSize: 12 }}>
          To
          <input
            aria-label="To date"
            type="date"
            value={dateTo}
            onChange={(event) => resetAnd(() => setDateTo(event.target.value))}
            style={{ display: 'block', marginTop: 4 }}
          />
        </label>
      </div>
      {query.isError && (
        <p className="fail" role="alert">
          The audit trail could not be loaded.
        </p>
      )}
      <div className="table-wrap">
        <table data-testid="audit-table">
          <thead>
            <tr>
              <SortableTh column="createdAt" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                When
              </SortableTh>
              <SortableTh column="eventType" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                Event
              </SortableTh>
              <SortableTh column="deal" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                Deal
              </SortableTh>
              <SortableTh column="layer" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                Layer
              </SortableTh>
              <SortableTh column="name" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                Name
              </SortableTh>
              <SortableTh column="summary" sort={sort} onSort={(column) => resetAnd(() => setSort((current) => toggleSort(current, column)))}>
                What changed
              </SortableTh>
            </tr>
          </thead>
          <tbody>
            {(page?.items ?? []).map((event) => (
              <AuditRow key={`${event.source}-${event.eventId}`} event={event} open={openId === event.eventId} onToggle={() => setOpenId((current) => (current === event.eventId ? null : event.eventId))} />
            ))}
            {!query.isLoading && (page?.items.length ?? 0) === 0 && (
              <tr>
                <td colSpan={6}>No events match.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 10, gap: 8 }}>
        <span style={{ fontSize: 12, color: 'var(--text-muted)' }} data-testid="audit-page-status">
          {query.isLoading ? 'Loading…' : `${from}–${to} of ${total}`}
        </span>
        <span style={{ display: 'flex', gap: 6 }}>
          <button type="button" className="btn" disabled={offset === 0} onClick={() => setOffset((current) => Math.max(0, current - PAGE))}>
            Previous
          </button>
          <button type="button" className="btn" disabled={offset + PAGE >= total} onClick={() => setOffset((current) => current + PAGE)}>
            Next
          </button>
        </span>
      </div>
    </div>
  );
}

function AuditRow({ event, open, onToggle }: { event: AuditEvent; open: boolean; onToggle: () => void }) {
  return (
    <>
      <tr>
        <td>{formatWhen(event.createdAt)}</td>
        <td className="mono">{event.eventType}</td>
        <td className="mono">{event.programmeId || '—'}</td>
        <td className="mono">{event.layerId || '—'}</td>
        <td>
          <div>{event.actorLabel}</div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{event.nameNote}</div>
        </td>
        <td>
          <button type="button" className="btn btn-ghost" onClick={onToggle} aria-expanded={open}>
            {event.summary}
          </button>
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={6}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              <div>
                <div style={{ fontSize: 11, fontWeight: 600 }}>Before</div>
                <pre className="mono" style={{ whiteSpace: 'pre-wrap', margin: 0 }}>{changeText(event.before)}</pre>
              </div>
              <div>
                <div style={{ fontSize: 11, fontWeight: 600 }}>After</div>
                <pre className="mono" style={{ whiteSpace: 'pre-wrap', margin: 0 }}>{changeText(event.after)}</pre>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
