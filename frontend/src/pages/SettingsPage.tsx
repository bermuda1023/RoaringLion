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
import {
  fractionFromPercent,
  getFundAssumptions,
  percentFromFraction,
  saveFundAssumptions,
  type FundAssumptions,
} from '../settings/fundAssumptions';
import { SETTINGS_SECTION_KEY } from '../components/TechnicalPriceNotice';
import '../styles/ask-kraken.css';

type Section = 'directory' | 'ai' | 'fund';

function initialSection(): Section {
  try {
    const next = sessionStorage.getItem(SETTINGS_SECTION_KEY);
    if (next === 'fund' || next === 'ai' || next === 'directory') return next;
  } catch {
    // Storage can be unavailable. Directory remains the opening section.
  }
  return 'directory';
}

function newId(prefix: string): string {
  const cryptoApi = globalThis.crypto;
  const suffix = cryptoApi?.randomUUID?.().replace(/-/g, '').slice(0, 12) ?? `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}-${suffix}`;
}

export function SettingsPage({ onBack }: { onBack: () => void }) {
  const [section, setSection] = useState<Section>(initialSection);
  useEffect(() => {
    try {
      sessionStorage.removeItem(SETTINGS_SECTION_KEY);
    } catch {
      // Leaving the key is harmless. The next open still names a section.
    }
  }, []);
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
        <button type="button" role="tab" aria-selected={section === 'fund'} onClick={() => setSection('fund')}>
          Fund assumptions
        </button>
      </div>
      {section === 'directory' ? <DirectorySettingsPanel /> : null}
      {section === 'ai' ? <AiSettingsPage embedded onBack={onBack} /> : null}
      {section === 'fund' ? <FundAssumptionsPanel /> : null}
    </div>
  );
}

function FundAssumptionsPanel() {
  const qc = useQueryClient();
  const assumptionsQ = useQuery({ queryKey: ['fund-assumptions'], queryFn: getFundAssumptions });
  const [yieldPct, setYieldPct] = useState('0');
  const [feePct, setFeePct] = useState('0');
  const [perfPct, setPerfPct] = useState('0');
  const [hurdlePct, setHurdlePct] = useState('0');
  const [targetPct, setTargetPct] = useState('0');
  const [brokeragePct, setBrokeragePct] = useState('0');
  const [frontingPct, setFrontingPct] = useState('0');
  const [opexPct, setOpexPct] = useState('0');
  const [marginPct, setMarginPct] = useState('0');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const data = assumptionsQ.data;
    if (!data) return;
    setYieldPct(percentFromFraction(data.collateralYieldPct));
    setFeePct(percentFromFraction(data.managementFeePct));
    setPerfPct(percentFromFraction(data.performanceFeePct));
    setHurdlePct(percentFromFraction(data.performanceHurdlePct));
    setTargetPct(percentFromFraction(data.targetReturnOnCapital));
    setBrokeragePct(percentFromFraction(data.brokeragePct));
    setFrontingPct(percentFromFraction(data.frontingAndTaxPct));
    setOpexPct(percentFromFraction(data.operatingExpensePct));
    setMarginPct(percentFromFraction(data.marginPct));
  }, [assumptionsQ.data]);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const saved = await saveFundAssumptions({
        collateralYieldPct: fractionFromPercent(yieldPct),
        managementFeePct: fractionFromPercent(feePct),
        performanceFeePct: fractionFromPercent(perfPct),
        performanceHurdlePct: fractionFromPercent(hurdlePct),
        targetReturnOnCapital: fractionFromPercent(targetPct),
        brokeragePct: fractionFromPercent(brokeragePct),
        frontingAndTaxPct: fractionFromPercent(frontingPct),
        operatingExpensePct: fractionFromPercent(opexPct),
        marginPct: fractionFromPercent(marginPct),
      });
      qc.setQueryData(['fund-assumptions'], saved);
      void qc.invalidateQueries({ queryKey: ['portfolio'] });
      void qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      void qc.invalidateQueries({ queryKey: ['dagEval'] });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  if (assumptionsQ.isError) {
    return <div className="error-banner">Fund assumptions could not be read. Nothing was treated as 0%.</div>;
  }
  const data: FundAssumptions | undefined = assumptionsQ.data;
  const net = (Number(yieldPct) || 0) - (Number(feePct) || 0);
  return (
    <section data-testid="fund-assumptions">
      <p>
        These rates are the only yield, fee, and technical pricing assumptions. Nothing is saved until you save it here.
        A blank setting is 0%. Net yield is gross collateral yield less the management fee, on fund capital.
        The performance fee and its hurdle apply to retro profit after fees and retro cost.
        Target return, central brokerage, fronting and tax, operating expense, and margin are the technical price.
        A brokerage stored on a deal is used instead of the central brokerage.
      </p>
      <p>{data?.source === 'saved' ? 'Using the saved rates.' : 'Nothing is saved yet. Every rate is 0%.'}</p>
      <p>
        {data?.technicalAssumptionsSaved
          ? 'Technical pricing rates are saved.'
          : 'Technical pricing rates are not saved. A technical price is not a full technical price until you save them, even at 0%.'}
      </p>
      <div style={{ display: 'grid', gap: 10, maxWidth: 420 }}>
        <label>
          Gross yield on collateral (%)
          <input aria-label="Gross yield on collateral percent" value={yieldPct} onChange={(e) => setYieldPct(e.target.value)} />
        </label>
        <label>
          Management fee (%)
          <input aria-label="Management fee percent" value={feePct} onChange={(e) => setFeePct(e.target.value)} />
        </label>
        <label>
          Performance fee (%)
          <input aria-label="Performance fee percent" value={perfPct} onChange={(e) => setPerfPct(e.target.value)} />
        </label>
        <label>
          Performance hurdle (%)
          <input aria-label="Performance hurdle percent" value={hurdlePct} onChange={(e) => setHurdlePct(e.target.value)} />
        </label>
        <label>
          Target return on capital (%)
          <input aria-label="Target return on capital percent" value={targetPct} onChange={(e) => setTargetPct(e.target.value)} />
        </label>
        <label>
          Central brokerage (%)
          <input aria-label="Central brokerage percent" value={brokeragePct} onChange={(e) => setBrokeragePct(e.target.value)} />
        </label>
        <label>
          Fronting and tax (%)
          <input aria-label="Fronting and tax percent" value={frontingPct} onChange={(e) => setFrontingPct(e.target.value)} />
        </label>
        <label>
          Operating expense (%)
          <input aria-label="Operating expense percent" value={opexPct} onChange={(e) => setOpexPct(e.target.value)} />
        </label>
        <label>
          Margin (%)
          <input aria-label="Technical margin percent" value={marginPct} onChange={(e) => setMarginPct(e.target.value)} />
        </label>
        <div>Net yield {net.toFixed(2)}% of fund capital.</div>
        <button type="button" className="btn" disabled={busy} onClick={() => void save()}>
          Save fund assumptions
        </button>
        {error ? <div className="error-banner">{error}</div> : null}
      </div>
      <h3>Change history</h3>
      <p>The name is unverified. There is no login.</p>
      {(data?.history.length ?? 0) === 0 ? <p>No changes saved.</p> : null}
      <ul>
        {(data?.history ?? []).map((row) => (
          <li key={row.changeId}>
            {row.changedAt} · {row.actorLabel || (row.enteredName ? `${row.enteredName} (unverified)` : 'not recorded')}
            {row.actorAddress ? ` · IP ${row.actorAddress}` : ''} · yield {(row.collateralYieldPct * 100).toFixed(2)}% · fee{' '}
            {(row.managementFeePct * 100).toFixed(2)}% · performance {(row.performanceFeePct * 100).toFixed(2)}% above{' '}
            {(row.performanceHurdlePct * 100).toFixed(2)}%
            {row.targetReturnOnCapital == null
              ? ''
              : ` · target ${((row.targetReturnOnCapital ?? 0) * 100).toFixed(2)}% · central brokerage ${((row.brokeragePct ?? 0) * 100).toFixed(2)}% · fronting ${((row.frontingAndTaxPct ?? 0) * 100).toFixed(2)}% · expense ${((row.operatingExpensePct ?? 0) * 100).toFixed(2)}% · margin ${((row.marginPct ?? 0) * 100).toFixed(2)}%`}
          </li>
        ))}
      </ul>
    </section>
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
