import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { api } from '../api/client';
import { SimSetReshaperCard } from '../components/SimSetReshaperCard';
import { SortableTh } from '../components/SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export function SimSetCatalog() {
  const qc = useQueryClient();
  const simSetsQ = useQuery({ queryKey: ['simSets'], queryFn: api.listSimSets });
  const [name, setName] = useState('');
  const [trialCol, setTrialCol] = useState('');
  const [eventCol, setEventCol] = useState('');
  const [lossCol, setLossCol] = useState('');
  const [rpCol, setRpCol] = useState('');
  const [numTrials, setNumTrials] = useState<number | ''>('');
  const [lossUnit, setLossUnit] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [sort, setSort] = useState<TableSort | null>(null);
  const onSort = (column: string) => setSort((current) => toggleSort(current, column));
  const simSets = sortBy(simSetsQ.data ?? [], sort, (s, column) => {
    switch (column) {
      case 'id':
        return s.simSetId;
      case 'name':
        return s.name;
      case 'kind':
        return s.isIndustryCatalog ? 'INDUSTRY ($B)' : s.sourceFormat;
      case 'catalogue':
        return s.eventCatalogId;
      case 'trials':
        return s.numTrials;
      case 'events':
        return s.totalEvents;
      case 'aal':
        return s.expectedAnnualLoss;
      case 'perils':
        return s.regionPerils.join(', ');
      case 'hash':
        return `#${s.contentHash.slice(0, 8)}`;
      default:
        return null;
    }
  });

  const uploadMut = useMutation({
    onMutate: () => setWarnings([]),
    mutationFn: () => {
      if (!file) throw new Error('Select a CSV or Parquet file first');
      const fd = new FormData();
      fd.append('file', file);
      fd.append('name', name);
      fd.append('num_trials', String(numTrials === '' ? '' : numTrials));
      fd.append('trial_col', trialCol);
      fd.append('event_col', eventCol);
      fd.append('loss_col', lossCol);
      fd.append('region_peril_col', rpCol);
      fd.append('loss_unit', lossUnit);
      return api.ingestYeltFile(fd);
    },
    onSuccess: (detail) => {
      setWarnings(detail.warnings ?? []);
      qc.invalidateQueries({ queryKey: ['simSets'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
    },
  });

  const sampleEltMut = useMutation({
    onMutate: () => setWarnings([]),
    mutationFn: () =>
      api.ingestElt({
        name: 'Sample Vendor ELT -> 50k YELT',
        eventCatalogId: 'SYNTH_CAT_V1',
        numTrials: 50000,
        currency: 'USD',
        seed: 2027,
        lossUnit: 'USD_M',
        rows: [
          { eventId: 9001, annualRate: 0.12, meanLoss: 45, sdIndep: 12, sdCorr: 6, regionPerilKey: 'US-FL-WS', dayOfYear: 250 },
          { eventId: 9002, annualRate: 0.06, meanLoss: 110, sdIndep: 25, sdCorr: 15, regionPerilKey: 'US-CA-EQ', dayOfYear: 180 },
          { eventId: 9003, annualRate: 0.25, meanLoss: 22, sdIndep: 6, sdCorr: 3, regionPerilKey: 'EU-DE-WS', dayOfYear: 30 },
        ],
      }),
    onSuccess: (detail) => {
      setWarnings(detail.warnings ?? []);
      qc.invalidateQueries({ queryKey: ['simSets'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
    },
  });

  return (
    <>
      <div className="card">
        <div className="card-title">
          <span>Registered Simulation Sets</span>
          <button className="btn" onClick={() => sampleEltMut.mutate()}>
            Simulate Sample ELT → 50k YELT
          </button>
        </div>
        <div className="table-wrap"><table>
          <thead>
            <tr>
              <SortableTh column="id" sort={sort} onSort={onSort}>Sim Set ID</SortableTh>
              <SortableTh column="name" sort={sort} onSort={onSort}>Name</SortableTh>
              <SortableTh column="kind" sort={sort} onSort={onSort}>Kind</SortableTh>
              <SortableTh column="catalogue" sort={sort} onSort={onSort}>Catalogue</SortableTh>
              <SortableTh column="trials" sort={sort} onSort={onSort} className="num">Trials</SortableTh>
              <SortableTh column="events" sort={sort} onSort={onSort} className="num">Events</SortableTh>
              <SortableTh column="aal" sort={sort} onSort={onSort} className="num">AAL</SortableTh>
              <SortableTh column="perils" sort={sort} onSort={onSort}>Granular Region-Perils</SortableTh>
              <SortableTh column="hash" sort={sort} onSort={onSort}>Hash</SortableTh>
            </tr>
          </thead>
          <tbody>
            {simSets.map((s) => (
              <tr key={s.simSetId}>
                <td style={{ fontFamily: 'var(--mono)', color: 'var(--teal)' }}>{s.simSetId}</td>
                <td style={{ fontWeight: 600 }}>{s.name}</td>
                <td>
                  <span className="badge">{s.isIndustryCatalog ? 'INDUSTRY ($B)' : s.sourceFormat}</span>
                </td>
                <td style={{ color: 'var(--text-muted)' }}>{s.eventCatalogId}</td>
                <td className="num">{s.numTrials.toLocaleString('en-US')}</td>
                <td className="num">{s.totalEvents.toLocaleString('en-US')}</td>
                <td className="num">
                  {s.expectedAnnualLoss != null
                    ? s.isIndustryCatalog
                      ? `$${s.expectedAnnualLoss.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}B`
                      : `$${s.expectedAnnualLoss.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}m`
                    : '—'}
                </td>
                <td className="wrap" style={{ fontSize: 11, color: 'var(--accent-soft)' }}>{s.regionPerils.join(', ')}</td>
                <td style={{ fontFamily: 'var(--mono)', fontSize: 11 }}>#{s.contentHash.slice(0, 8)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      </div>

      <SimSetReshaperCard simSets={simSetsQ.data ?? []} />

      <div className="card">
        <div className="card-title">
          <span>Upload Event Loss Table</span>
        </div>
        <p style={{ margin: '0 0 8px', fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          Declare the catalogue trial count and whether losses are dollars, millions, or billions.
          A YELT may omit years with no loss. Amounts are never rescaled from their size.
        </p>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <input type="file" aria-label="Event loss table file" accept=".csv,.parquet" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <input aria-label="Simulation set name" value={name} autoComplete="off" onChange={(e) => setName(e.target.value)} placeholder="Simulation Set Name" style={{ width: 180 }} />
          <input aria-label="Trial column" value={trialCol} autoComplete="off" onChange={(e) => setTrialCol(e.target.value)} placeholder="e.g. trial_id" style={{ width: 110 }} />
          <input aria-label="Event column" value={eventCol} autoComplete="off" onChange={(e) => setEventCol(e.target.value)} placeholder="e.g. event_id" style={{ width: 110 }} />
          <input aria-label="Loss column" value={lossCol} autoComplete="off" onChange={(e) => setLossCol(e.target.value)} placeholder="e.g. loss_m" style={{ width: 130 }} />
          <input aria-label="Region peril column" value={rpCol} autoComplete="off" onChange={(e) => setRpCol(e.target.value)} placeholder="e.g. region_peril_key" style={{ width: 160 }} />
          <input
            type="number"
            aria-label="Number of trials"
            value={numTrials}
            placeholder="Trials"
            onChange={(e) => setNumTrials(e.target.value.trim() === '' ? '' : Number(e.target.value))}
            style={{ width: 85 }}
          />
          <select aria-label="Loss unit" value={lossUnit} onChange={(e) => setLossUnit(e.target.value)}>
            <option value="">Loss unit</option>
            <option value="USD_M">Millions ($M)</option>
            <option value="USD">Dollars</option>
            <option value="USD_B">Billions ($B)</option>
          </select>
          <button
            className="btn"
            disabled={
              !file ||
              uploadMut.isPending ||
              !name.trim() ||
              !trialCol.trim() ||
              !eventCol.trim() ||
              !lossCol.trim() ||
              !rpCol.trim() ||
              numTrials === '' ||
              !Number.isFinite(numTrials) ||
              numTrials <= 0 ||
              !lossUnit
            }
            onClick={() => uploadMut.mutate()}
          >
            {uploadMut.isPending ? 'Ingesting...' : 'Ingest to Parquet'}
          </button>
        </div>
        {uploadMut.isError && (
          <div role="alert" style={{ marginTop: 8, color: 'var(--negative)', fontSize: 'var(--fs-sm)' }}>
            {uploadMut.error instanceof Error ? uploadMut.error.message : 'Upload failed.'}
          </div>
        )}
        {sampleEltMut.isError && (
          <div role="alert" style={{ marginTop: 8, color: 'var(--negative)', fontSize: 'var(--fs-sm)' }}>
            {sampleEltMut.error instanceof Error ? sampleEltMut.error.message : 'ELT simulation failed.'}
          </div>
        )}
        {warnings.length > 0 && (
          <div role="status" style={{ marginTop: 8, color: 'var(--text-muted)', fontSize: 'var(--fs-sm)' }}>
            {warnings.join(' ')}
          </div>
        )}
      </div>
    </>
  );
}
