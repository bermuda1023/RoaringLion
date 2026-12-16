import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { SortableTh } from '../components/SortableTh';
import { AiSettingsPage } from './AiSettingsPage';
import {
  directoryBody,
  getDirectory,
  putDirectory,
  type BrokerContact,
  type DirectoryBody,
  type DirectoryEntry,
  type DirectorySettings,
} from '../settings/directory';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';
import '../styles/ask-kraken.css';

type Section = 'directory' | 'ai';

function newId(prefix: string): string {
  const cryptoApi = globalThis.crypto;
  const suffix = cryptoApi?.randomUUID?.().replace(/-/g, '').slice(0, 12) ?? `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}-${suffix}`;
}

export function SettingsPage({ onBack }: { onBack: () => void }) {
  const [section, setSection] = useState<Section>('directory');
  return (
    <div className="settings-page" data-testid="settings-page">
      <div className="ask-actions">
        <button type="button" className="btn btn-ghost" onClick={onBack}>
          Back
        </button>
      </div>
      <h2>Settings</h2>
      <div className="ask-seg" role="tablist" aria-label="Settings sections">
        <button
          type="button"
          role="tab"
          aria-selected={section === 'directory'}
          onClick={() => setSection('directory')}
        >
          Directory &amp; Reference Data
        </button>
        <button type="button" role="tab" aria-selected={section === 'ai'} onClick={() => setSection('ai')}>
          AI
        </button>
      </div>
      {section === 'directory' ? <DirectorySettingsPanel /> : <AiSettingsPage embedded onBack={onBack} />}
    </div>
  );
}

function DirectorySettingsPanel() {
  const qc = useQueryClient();
  const directoryQ = useQuery({ queryKey: ['directory-settings'], queryFn: getDirectory });
  const [draft, setDraft] = useState<DirectorySettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (directoryQ.data) setDraft(directoryQ.data);
  }, [directoryQ.data]);

  const persist = async (next: DirectorySettings) => {
    const body: DirectoryBody = directoryBody(next);
    setDraft({ ...next, source: 'saved' });
    setBusy(true);
    setError(null);
    try {
      const saved = await putDirectory(body);
      setDraft(saved);
      qc.setQueryData(['directory-settings'], saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      void qc.invalidateQueries({ queryKey: ['directory-settings'] });
    } finally {
      setBusy(false);
    }
  };

  if (directoryQ.isPending && !draft) return <p>Loading directory.</p>;
  if ((directoryQ.isError && !draft) || !draft) {
    return <div className="error-banner">{String((directoryQ.error as Error)?.message ?? 'Directory is unavailable.')}</div>;
  }

  const editEntries = (key: 'underwriters' | 'pricingAnalysts' | 'brokerCompanies', rows: DirectoryEntry[]) => {
    setDraft({ ...draft, [key]: rows });
  };
  const commitEntries = (key: 'underwriters' | 'pricingAnalysts' | 'brokerCompanies', rows: DirectoryEntry[]) => {
    const next = { ...draft, [key]: rows };
    setDraft(next);
    void persist(next);
  };

  return (
    <div data-testid="directory-settings">
      <p className="ask-muted">
        {draft.source === 'saved'
          ? 'This is the directory you saved. Removing a name here leaves programmes that already use it unchanged.'
          : 'These names are the distinct values already stored on programmes. Add, edit, or remove a row to keep your own list.'}
      </p>
      {error ? <div className="error-banner">{error}</div> : null}
      <NameDirectory
        title="Underwriters"
        testId="directory-underwriters"
        addLabel="New underwriter"
        rows={draft.underwriters}
        busy={busy}
        onEdit={(rows) => editEntries('underwriters', rows)}
        onCommit={(rows) => commitEntries('underwriters', rows)}
        idPrefix="uw"
      />
      <NameDirectory
        title="Pricing Analysts"
        testId="directory-pricing-analysts"
        addLabel="New pricing analyst"
        rows={draft.pricingAnalysts}
        busy={busy}
        onEdit={(rows) => editEntries('pricingAnalysts', rows)}
        onCommit={(rows) => commitEntries('pricingAnalysts', rows)}
        idPrefix="pa"
      />
      <NameDirectory
        title="Broker Companies"
        testId="directory-brokers"
        addLabel="New broker company"
        rows={draft.brokerCompanies}
        busy={busy}
        onEdit={(rows) => editEntries('brokerCompanies', rows)}
        onCommit={(rows) => commitEntries('brokerCompanies', rows)}
        idPrefix="br"
      />
      <ContactDirectory
        rows={draft.brokerContacts}
        companies={draft.brokerCompanies}
        busy={busy}
        onEdit={(rows) => setDraft({ ...draft, brokerContacts: rows })}
        onCommit={(rows) => {
          const next = { ...draft, brokerContacts: rows };
          setDraft(next);
          void persist(next);
        }}
      />
    </div>
  );
}

function NameDirectory({
  title,
  testId,
  addLabel,
  rows,
  busy,
  onEdit,
  onCommit,
  idPrefix,
}: {
  title: string;
  testId: string;
  addLabel: string;
  rows: DirectoryEntry[];
  busy: boolean;
  onEdit: (rows: DirectoryEntry[]) => void;
  onCommit: (rows: DirectoryEntry[]) => void;
  idPrefix: string;
}) {
  const [sort, setSort] = useState<TableSort | null>(null);
  const [adding, setAdding] = useState('');
  const sorted = sortBy(rows, sort, (row) => row.name);
  return (
    <section className="ai-section" aria-label={title} data-testid={testId}>
      <h3>{title}</h3>
      <div className="table-wrap">
        <table className="directory-table">
          <thead>
            <tr>
              <SortableTh column="name" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>
                Name
              </SortableTh>
              <SortableTh column="actions" sort={sort} onSort={() => undefined} sortable={false} resizable={false}>
                {''}
              </SortableTh>
            </tr>
          </thead>
          <tbody>
            {sorted.map((row) => (
              <tr key={row.id}>
                <td>
                  <input
                    aria-label={`${title} ${row.name}`}
                    value={row.name}
                    disabled={busy}
                    onChange={(event) => onEdit(rows.map((item) => (item.id === row.id ? { ...item, name: event.target.value } : item)))}
                    onBlur={() => {
                      const cleaned = row.name.trim();
                      if (!cleaned) {
                        onCommit(rows.filter((item) => item.id !== row.id));
                        return;
                      }
                      onCommit(rows.map((item) => (item.id === row.id ? { ...item, name: cleaned } : item)));
                    }}
                  />
                </td>
                <td>
                  <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => onCommit(rows.filter((item) => item.id !== row.id))}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
            {sorted.length === 0 ? (
              <tr>
                <td colSpan={2}>No names yet.</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      <div className="settings-add">
        <input
          aria-label={addLabel}
          value={adding}
          disabled={busy}
          onChange={(event) => setAdding(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') {
              event.preventDefault();
              const name = adding.trim();
              if (!name) return;
              onCommit([...rows, { id: newId(idPrefix), name }]);
              setAdding('');
            }
          }}
        />
        <button
          type="button"
          className="btn"
          disabled={busy || !adding.trim()}
          onClick={() => {
            const name = adding.trim();
            if (!name) return;
            onCommit([...rows, { id: newId(idPrefix), name }]);
            setAdding('');
          }}
        >
          Add
        </button>
      </div>
    </section>
  );
}

function ContactDirectory({
  rows,
  companies,
  busy,
  onEdit,
  onCommit,
}: {
  rows: BrokerContact[];
  companies: DirectoryEntry[];
  busy: boolean;
  onEdit: (rows: BrokerContact[]) => void;
  onCommit: (rows: BrokerContact[]) => void;
}) {
  const [sort, setSort] = useState<TableSort | null>(null);
  const [name, setName] = useState('');
  const [companyId, setCompanyId] = useState('');
  const [email, setEmail] = useState('');
  const [phone, setPhone] = useState('');
  const companyName = (id: string | null) => companies.find((row) => row.id === id)?.name ?? '';
  const sorted = sortBy(rows, sort, (row, column) => {
    if (column === 'company') return companyName(row.companyId);
    if (column === 'email') return row.email ?? '';
    if (column === 'phone') return row.phone ?? '';
    return row.name;
  });

  const add = () => {
    const cleaned = name.trim();
    if (!cleaned) return;
        onCommit([
          ...rows,
          {
            id: newId('ct'),
            name: cleaned,
            companyId: companyId || null,
            email: email.trim() || null,
            phone: phone.trim() || null,
          },
        ]);
    setName('');
    setEmail('');
    setPhone('');
  };

  return (
    <section className="ai-section" aria-label="Broker Contacts" data-testid="directory-contacts">
      <h3>Broker Contacts</h3>
      <div className="table-wrap">
        <table className="directory-table">
          <thead>
            <tr>
              <SortableTh column="name" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Name</SortableTh>
              <SortableTh column="company" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Company</SortableTh>
              <SortableTh column="email" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Email</SortableTh>
              <SortableTh column="phone" sort={sort} onSort={(column) => setSort((current) => toggleSort(current, column))}>Phone</SortableTh>
              <SortableTh column="actions" sort={sort} onSort={() => undefined} sortable={false} resizable={false}>{''}</SortableTh>
            </tr>
          </thead>
          <tbody>
            {sorted.map((row) => (
              <tr key={row.id}>
                <td>
                  <input
                    aria-label={`Broker contact ${row.name}`}
                    value={row.name}
                    disabled={busy}
                    onChange={(event) => onEdit(rows.map((item) => (item.id === row.id ? { ...item, name: event.target.value } : item)))}
                    onBlur={() => onCommit(rows.map((item) => (item.id === row.id ? { ...item, name: item.name.trim() } : item)).filter((item) => item.name))}
                  />
                </td>
                <td>
                  <select
                    aria-label={`Company for ${row.name}`}
                    value={row.companyId ?? ''}
                    disabled={busy}
                    onChange={(event) => onCommit(rows.map((item) => (
                      item.id === row.id ? { ...item, companyId: event.target.value || null } : item
                    )))}
                  >
                    <option value="">No company</option>
                    {row.companyId && !companies.some((company) => company.id === row.companyId) ? (
                      <option value={row.companyId}>{row.companyId}</option>
                    ) : null}
                    {companies.map((company) => (
                      <option key={company.id} value={company.id}>{company.name}</option>
                    ))}
                  </select>
                </td>
                <td>
                  <input
                    aria-label={`Email for ${row.name}`}
                    value={row.email ?? ''}
                    disabled={busy}
                    onChange={(event) => onEdit(rows.map((item) => (
                      item.id === row.id ? { ...item, email: event.target.value || null } : item
                    )))}
                    onBlur={() => onCommit(rows)}
                  />
                </td>
                <td>
                  <input
                    aria-label={`Phone for ${row.name}`}
                    value={row.phone ?? ''}
                    disabled={busy}
                    onChange={(event) => onEdit(rows.map((item) => (
                      item.id === row.id ? { ...item, phone: event.target.value || null } : item
                    )))}
                    onBlur={() => onCommit(rows)}
                  />
                </td>
                <td>
                  <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => onCommit(rows.filter((item) => item.id !== row.id))}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
            {sorted.length === 0 ? (
              <tr>
                <td colSpan={5}>No contacts yet.</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      <div className="settings-add">
        <input aria-label="New broker contact" value={name} disabled={busy} onChange={(event) => setName(event.target.value)} />
        <select aria-label="New contact company" value={companyId} disabled={busy} onChange={(event) => setCompanyId(event.target.value)}>
          <option value="">No company</option>
          {companies.map((company) => (
            <option key={company.id} value={company.id}>{company.name}</option>
          ))}
        </select>
        <input aria-label="New contact email" value={email} disabled={busy} placeholder="Email" onChange={(event) => setEmail(event.target.value)} />
        <input aria-label="New contact phone" value={phone} disabled={busy} placeholder="Phone" onChange={(event) => setPhone(event.target.value)} />
        <button type="button" className="btn" disabled={busy || !name.trim()} onClick={add}>
          Add
        </button>
      </div>
    </section>
  );
}
