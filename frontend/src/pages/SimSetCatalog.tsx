import { moneyIn } from '../utils/format';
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
  const [catalogId, setCatalogId] = useState('RMS_CATALOG');
  const [region, setRegion] = useState('');
  const [peril, setPeril] = useState('');
  const [vendor, setVendor] = useState('RMS');
  const [file, setFile] = useState<File | null>(null);
  const [rateFile, setRateFile] = useState<File | null>(null);
  const [assignNonSeasonalDays, setAssignNonSeasonalDays] = useState(false);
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
        return s.isIndustryCatalog ? `INDUSTRY (${moneyIn(s.currency).unitB})` : s.sourceFormat;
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
      fd.append('event_catalog_id', catalogId.trim() || 'SYNTH_CAT_V1');
      fd.append('num_trials', String(numTrials === '' ? '' : numTrials));
      fd.append('trial_col', trialCol);
      fd.append('event_col', eventCol);
      fd.append('loss_col', lossCol);
      fd.append('region_peril_col', rpCol);
      fd.append('loss_unit', lossUnit);
      if (region.trim()) fd.append('region', region.trim());
      if (peril.trim()) fd.append('peril', peril.trim());
      if (vendor.trim()) fd.append('vendor', vendor.trim());
      if (assignNonSeasonalDays) fd.append('assign_non_seasonal_days', 'true');
      if (rateFile) fd.append('event_rate_file', rateFile);
      return api.ingestLossFile(fd);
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
        name: 'Sample Vendor ELT -> 100k YELT',
        eventCatalogId: 'SYNTH_CAT_V1',
        numTrials: 100000,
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
            Simulate Sample ELT → 100k YELT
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
                  <span className="badge">{s.isIndustryCatalog ? `INDUSTRY (${moneyIn(s.currency).unitB})` : s.sourceFormat}</span>
                </td>
                <td style={{ color: 'var(--text-muted)' }}>{s.eventCatalogId}</td>
                <td className="num">{s.numTrials.toLocaleString('en-US')}</td>
                <td className="num">{s.totalEvents.toLocaleString('en-US')}</td>
                <td className="num">
                  {s.expectedAnnualLoss != null
                    ? s.isIndustryCatalog
                      ? `${moneyIn(s.currency).mark}${s.expectedAnnualLoss.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}B`
                      : `${moneyIn(s.currency).mark}${s.expectedAnnualLoss.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}m`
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
          <span>Upload ELT, PLT, or YELT/YLT</span>
        </div>
        <p style={{ margin: '0 0 8px', fontSize: 'var(--fs-xs)', color: 'var(--text-muted)' }}>
          CSV, gzipped CSV (<code>.csv.gz</code>), or Parquet (up to 5M ELT rows, simulated in parallel via the Rust Rayon kernel).
          RMS ELT headers such as EventId, Loss, Standard Deviation Independent,
          Standard Deviation Correlated, and Exposure are recognised. Declare dollars, thousands,
          millions, or billions. Amounts are never rescaled from their size. An ELT without Rate
          needs the matching event-rate table for the same catalogue. Vendor ELTs simulate to
          100,000 years on the platform.
        </p>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <input type="file" aria-label="Event loss table file" accept=".csv,.csv.gz,.gz,.parquet" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <input type="file" aria-label="Event rate table file" accept=".csv,.csv.gz,.gz,.parquet" onChange={(e) => setRateFile(e.target.files?.[0] ?? null)} />
          <input aria-label="Simulation set name" value={name} autoComplete="off" onChange={(e) => setName(e.target.value)} placeholder="Simulation Set Name" style={{ width: 180 }} />
          <input aria-label="Vendor catalogue id" value={catalogId} autoComplete="off" onChange={(e) => setCatalogId(e.target.value)} placeholder="Catalogue id" style={{ width: 140 }} />
          <input aria-label="Vendor" value={vendor} autoComplete="off" onChange={(e) => setVendor(e.target.value)} placeholder="RMS or AIR" style={{ width: 90 }} />
          <input aria-label="Region" value={region} autoComplete="off" onChange={(e) => setRegion(e.target.value)} placeholder="Region e.g. US-HI" style={{ width: 120 }} />
          <input aria-label="Peril" value={peril} autoComplete="off" onChange={(e) => setPeril(e.target.value)} placeholder="Peril e.g. WS" style={{ width: 90 }} />
          <input aria-label="Trial column" value={trialCol} autoComplete="off" onChange={(e) => setTrialCol(e.target.value)} placeholder="Year / trial (YELT)" style={{ width: 130 }} />
          <input aria-label="Event column" value={eventCol} autoComplete="off" onChange={(e) => setEventCol(e.target.value)} placeholder="EventID" style={{ width: 110 }} />
          <input aria-label="Loss column" value={lossCol} autoComplete="off" onChange={(e) => setLossCol(e.target.value)} placeholder="Loss" style={{ width: 110 }} />
          <input aria-label="Region peril column" value={rpCol} autoComplete="off" onChange={(e) => setRpCol(e.target.value)} placeholder="region_peril_key" style={{ width: 150 }} />
          <input
            type="number"
            aria-label="Number of trials"
            value={numTrials}
            placeholder="YELT trials"
            onChange={(e) => setNumTrials(e.target.value.trim() === '' ? '' : Number(e.target.value))}
            style={{ width: 100 }}
          />
          <select aria-label="Loss unit" value={lossUnit} onChange={(e) => setLossUnit(e.target.value)}>
            <option value="">Loss unit</option>
            <option value="USD_M">Millions ($M)</option>
            <option value="USD_K">Thousands ($K)</option>
            <option value="USD">Dollars</option>
            <option value="USD_B">Billions ($B)</option>
          </select>
          <label
            style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: 'var(--fs-xs)', color: 'var(--text-muted)', cursor: 'pointer' }}
            title="For non-seasonal perils like Earthquake where RMS event-rate tables omit Day, assign a deterministic catalog-seeded 1-365 day shared across all deals."
          >
            <input
              type="checkbox"
              checked={assignNonSeasonalDays}
              onChange={(e) => setAssignNonSeasonalDays(e.target.checked)}
            />
            Uniform EQ days if Rate omits Day
          </label>
          <button
            className="btn"
            disabled={!file || uploadMut.isPending || !name.trim() || !lossUnit || !catalogId.trim()}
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
