import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { api, type AuditEvent } from '../api/client';
import { buildAppPath } from '../utils/urlRouting';
import { SortableTh } from './SortableTh';
import { toggleSort, type TableSort } from '../utils/tableSort';

const PAGE = 50;

const EVENT_LABELS: Record<string, string> = {
  DEAL_BIND: 'Bind',
  UNBIND: 'Unbind',
  AMEND: 'Amendment',
  STATUS_CHANGE: 'Status change',
  RENEWAL: 'Renewal',
  DELETE: 'Delete',
  DEAL_CREATE: 'Deal created',
  DEAL_EDIT: 'Deal edit',
  LAYER_EDIT: 'Layer edit',
  GRAPH_EDIT: 'Structure edit',
  UPLIFT_EDIT: 'Uplift edit',
  RATE_CHANGE: 'Rate change',
  SETTINGS_CHANGE: 'Settings',
  EXPOSURE_TREND: 'Exposure trend',
  EXPOSURE_LINKS: 'Exposure links',
  SIM_SET_INGEST_YELT: 'Loss upload',
  SIM_SET_INGEST_ELT: 'Loss upload',
  SUBMISSION_INTAKE_CONFIRM: 'Submission',
  CAT_RECIPE_BIND_LOCK: 'Recipe lock',
  CLAIM_EDIT: 'Claim edit',
  OPTIMIZER_SAVE: 'Portfolio save',
  PORTFOLIO_ROLLUP: 'Rollup',
  PORTFOLIO_COMPARE: 'Comparison',
  BURN_COST: 'Burn',
  SHAPE_TIV: 'Shape TIV',
  DAG_EVAL: 'Structure evaluation',
  EXPOSURE_LINEAGE: 'Exposure lineage',
  EDM_GEO_ROLLUP: 'Exposure rollup',
};

function eventLabel(type: string): string {
  return EVENT_LABELS[type] ?? type.replaceAll('_', ' ').toLowerCase().replace(/^\w/, (ch) => ch.toUpperCase());
}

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
  const [deal, setDeal] = useState('');
  const [appliedDeal, setAppliedDeal] = useState('');
  const [layerId, setLayerId] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [appliedName, setAppliedName] = useState('');
  const [sort, setSort] = useState<TableSort>({ column: 'createdAt', dir: 'desc' });
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);

  const query = useQuery({
    queryKey: ['audit', group, programmeId ?? '', eventType, appliedName, appliedDeal, layerId, dateFrom, dateTo, sort.column, sort.dir, offset],
    queryFn: () =>
      api.searchAudit({
        group,
        programmeId: programmeId || undefined,
        deal: appliedDeal || undefined,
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
          {programmeId ? 'This deal' : 'All deals'}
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
            {Object.entries(EVENT_LABELS).map(([type, label]) => (
              <option key={type} value={type}>
                {label}
              </option>
            ))}
          </select>
        </label>
        {!programmeId && (
          <label style={{ fontSize: 12 }}>
            Deal
            <input
              aria-label="Deal"
              value={deal}
              onChange={(event) => setDeal(event.target.value)}
              onBlur={() => resetAnd(() => setAppliedDeal(deal.trim()))}
              onKeyDown={(event) => {
                if (event.key === 'Enter') resetAnd(() => setAppliedDeal(deal.trim()));
              }}
              style={{ display: 'block', marginTop: 4 }}
            />
          </label>
        )}
        <label style={{ fontSize: 12 }}>
          Name or address
          <input
            aria-label="Name or address"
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
        <table data-testid="audit-table" style={{ minWidth: 880 }}>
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
                <span>
                  Name
                  <span style={{ display: 'block', fontWeight: 400, fontSize: 10, color: 'var(--text-muted)', whiteSpace: 'normal' }}>
                    An address is not a name. People in the same office can share one address.
                  </span>
                </span>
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

function dealHref(programmeId: string): string {
  return buildAppPath({ tab: 'cms', programmeId, subView: 'history' });
}

function layerHref(programmeId: string): string {
  return buildAppPath({ tab: 'cms', programmeId, subView: 'layers' });
}

function AuditRow({ event, open, onToggle }: { event: AuditEvent; open: boolean; onToggle: () => void }) {
  const dealName = event.programmeName || event.programmeId || '';
  const layerName = event.layerLabel || event.layerId || '';
  const changes = event.changes ?? [];
  return (
    <>
      <tr>
        <td style={{ whiteSpace: 'nowrap' }}>{formatWhen(event.createdAt)}</td>
        <td>{eventLabel(event.eventType)}</td>
        <td style={{ whiteSpace: 'normal' }}>
          {event.programmeId && dealName ? (
            <a href={dealHref(event.programmeId)}>{dealName}</a>
          ) : (
            '—'
          )}
        </td>
        <td style={{ whiteSpace: 'normal' }}>
          {event.programmeId && layerName ? (
            <a href={layerHref(event.programmeId)}>{layerName}</a>
          ) : (
            '—'
          )}
        </td>
        <td>
          <div>
            {event.systemJob ? 'System' : event.actorName || (event.actorAddress ? `IP ${event.actorAddress}` : event.actorLabel)}
            {event.actorName && event.actorAddress ? ` · IP ${event.actorAddress}` : ''}
          </div>
          <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
            {event.systemJob ? event.systemJob : event.nameNote}
          </div>
        </td>
        <td style={{ whiteSpace: 'normal', minWidth: 220 }}>
          <div>{event.summary}</div>
          {event.readNote && (
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 2 }}>{event.readNote}</div>
          )}
          {changes.length > 0 && (
            <button type="button" className="btn btn-ghost" onClick={onToggle} aria-expanded={open} style={{ marginTop: 4 }}>
              {open ? 'Hide changes' : 'Show changes'}
            </button>
          )}
        </td>
      </tr>
      {open && changes.length > 0 && (
        <tr>
          <td colSpan={6}>
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {changes.map((change) => (
                <li key={`${change.label}-${change.before}-${change.after}`}>
                  <strong>{change.label}:</strong> {change.before} → {change.after}
                </li>
              ))}
            </ul>
          </td>
        </tr>
      )}
    </>
  );
}
