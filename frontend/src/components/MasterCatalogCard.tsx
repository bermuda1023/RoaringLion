import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson } from '../api/client';
import { SortableTh } from './SortableTh';
import { sortBy, toggleSort, type TableSort } from '../utils/tableSort';

export interface MasterCatalogCandidate {
  simSetId: string;
  name: string;
  eventCatalogId: string;
  vendor?: string | null;
  numTrials: number;
  regionPerils: string[];
}

export interface MasterCatalogConfig {
  masterCatalogVendor: 'RMS' | 'AIR';
  masterCatalogId: string;
  defaultOverlapRho: number;
  perilRegionRho: Record<string, number>;
  resolvedMasterSimSetId: string;
  resolvedMasterCatalogId: string;
  availableMasters: MasterCatalogCandidate[];
  bookViews?: { simSetId: string; yearsNote?: string }[];
}

interface RhoRow {
  regionPeril: string;
  rho: number;
}

export function MasterCatalogCard({ defaultCollapsed = false }: { defaultCollapsed?: boolean } = {}) {
  const qc = useQueryClient();
  const [collapsed, setCollapsed] = useState(defaultCollapsed);
  const cfgQ = useQuery({
    queryKey: ['masterCatalog'],
    queryFn: () => fetchJson<MasterCatalogConfig>('/api/cat-models/master-catalog'),
  });

  const [vendor, setVendor] = useState<'RMS' | 'AIR'>('RMS');
  const [catalogId, setCatalogId] = useState('');
  const [defaultRho, setDefaultRho] = useState('0.70');
  const [rhoMap, setRhoMap] = useState<Record<string, number>>({});
  const [newKey, setNewKey] = useState('');
  const [newRho, setNewRho] = useState('0.70');
  const [sort, setSort] = useState<TableSort | null>(null);
  const [savedNotice, setSavedNotice] = useState('');

  useEffect(() => {
    if (!cfgQ.data) return;
    if (cfgQ.data.masterCatalogVendor === 'RMS' || cfgQ.data.masterCatalogVendor === 'AIR') {
      setVendor(cfgQ.data.masterCatalogVendor);
    }
    setCatalogId(cfgQ.data.masterCatalogId || '');
    if (typeof cfgQ.data.defaultOverlapRho === 'number' && Number.isFinite(cfgQ.data.defaultOverlapRho)) {
      setDefaultRho(cfgQ.data.defaultOverlapRho.toFixed(2));
    }
    setRhoMap(cfgQ.data.perilRegionRho && typeof cfgQ.data.perilRegionRho === 'object' ? cfgQ.data.perilRegionRho : {});
  }, [cfgQ.data]);

  const saveMut = useMutation({
    mutationFn: async () => {
      const parsedDefault = Number(defaultRho);
      if (!Number.isFinite(parsedDefault) || parsedDefault < 0 || parsedDefault > 1) {
        throw new Error('Default overlapping rho must be between 0.00 and 1.00.');
      }
      return fetchJson<MasterCatalogConfig>('/api/cat-models/master-catalog', {
        method: 'PUT',
        body: JSON.stringify({
          masterCatalogVendor: vendor,
          masterCatalogId: catalogId,
          defaultOverlapRho: parsedDefault,
          perilRegionRho: rhoMap,
        }),
      });
    },
    onSuccess: () => {
      setSavedNotice('Master catalogue settings saved. Cross-vendor book views will align to this master.');
      void qc.invalidateQueries({ queryKey: ['masterCatalog'] });
      void qc.invalidateQueries({ queryKey: ['cat-model-connections'] });
      void qc.invalidateQueries({ queryKey: ['programmes'] });
      void qc.invalidateQueries({ queryKey: ['contracts'] });
      void qc.invalidateQueries({ queryKey: ['dagEval'] });
      void qc.invalidateQueries({ queryKey: ['dagEvalModel'] });
      void qc.invalidateQueries({ queryKey: ['layerPerilCatEl'] });
      void qc.invalidateQueries({ queryKey: ['portfolio'] });
      void qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      void qc.invalidateQueries({ queryKey: ['contractDossier'] });
    },
  });

  const addOverride = () => {
    const key = newKey.trim().toUpperCase();
    const val = Number(newRho);
    if (!key || !Number.isFinite(val) || val < 0 || val > 1) return;
    setRhoMap((prev) => ({ ...prev, [key]: Math.round(val * 10000) / 10000 }));
    setNewKey('');
    setSavedNotice('');
  };

  const rows: RhoRow[] = sortBy(
    Object.entries(rhoMap).map(([regionPeril, rho]) => ({ regionPeril, rho })),
    sort,
    (row, col) => (col === 'rho' ? row.rho : row.regionPeril),
  );

  const ownYears = (cfgQ.data?.bookViews ?? []).filter((v) => v.yearsNote);

  return (
    <div className="card" data-testid="master-catalog-card" style={{ marginBottom: 14 }}>
      <div className="card-title">
        <button
          type="button"
          className="btn btn-ghost"
          onClick={() => setCollapsed((v) => !v)}
          style={{ padding: '2px 8px', fontSize: 12, fontWeight: 700, border: 'none' }}
          aria-expanded={!collapsed}
        >
          {collapsed ? '▸' : '▾'} Master Catalogue &amp; Cross-Vendor Roll-Up
        </button>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          {collapsed && (
            <span className="badge" style={{ fontSize: 11 }}>
              {vendor} · ρ = {defaultRho}
            </span>
          )}
          {!collapsed && (
            <button
              type="button"
              className="btn"
              disabled={saveMut.isPending}
              onClick={() => {
                setSavedNotice('');
                saveMut.mutate();
              }}
              data-testid="save-master-catalog-btn"
            >
              {saveMut.isPending ? 'Saving…' : 'Save Master Settings'}
            </button>
          )}
        </div>
      </div>

      {!collapsed && (
      <>

      <p style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 0, marginBottom: 10 }}>
        Portfolio UNL and retro roll up on one active 100,000-year master catalogue. Deals on the master vendor match
        <code> (trial, EventID)</code> directly. Single-vendor deals from the other vendor map onto this master by
        peril-region Gaussian copula (Iman-Conover) at the configured <code>rho</code>; non-overlapping perils map
        independently at <code>rho = 0.00</code>. Standalone deal EL, OEP, and AEP stay exact on each deal&apos;s native view.
      </p>

      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'flex-end', marginBottom: 12 }}>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12 }}>
          Master vendor
          <select
            aria-label="Master catalogue vendor"
            data-testid="master-catalog-vendor"
            value={vendor}
            onChange={(e) => {
              setVendor(e.target.value as 'RMS' | 'AIR');
              setSavedNotice('');
            }}
          >
            <option value="RMS">RMS</option>
            <option value="AIR">AIR</option>
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, minWidth: 260 }}>
          Master catalogue (100,000-year table)
          <select
            aria-label="Master catalogue ID"
            data-testid="master-catalog-id"
            value={catalogId}
            onChange={(e) => {
              setCatalogId(e.target.value);
              setSavedNotice('');
            }}
          >
            <option value="">Platform default (SYNTH_CAT_V1)</option>
            {(cfgQ.data?.availableMasters ?? []).map((item) => (
              <option key={item.simSetId} value={item.simSetId}>
                {item.vendor ? `[${item.vendor}] ` : ''}
                {item.name} ({item.eventCatalogId})
              </option>
            ))}
          </select>
        </label>

        <label style={{ display: 'flex', flexDirection: 'column', gap: 4, fontSize: 12, width: 150 }}>
          Default overlap rho
          <input
            type="number"
            aria-label="Default overlap rho"
            data-testid="master-default-rho"
            min={0}
            max={1}
            step={0.05}
            value={defaultRho}
            onChange={(e) => {
              setDefaultRho(e.target.value);
              setSavedNotice('');
            }}
          />
        </label>

        {cfgQ.data && (
          <div style={{ fontSize: 11, color: 'var(--text-muted)', paddingBottom: 6 }}>
            Active master table: <code>{cfgQ.data.resolvedMasterSimSetId}</code>
          </div>
        )}
      </div>

      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 8 }}>
        <input
          type="text"
          aria-label="Peril-region override key"
          placeholder="Region-peril (e.g. US-FL-WS)"
          value={newKey}
          onChange={(e) => setNewKey(e.target.value)}
          style={{ width: 200 }}
        />
        <input
          type="number"
          aria-label="Peril-region override rho"
          min={0}
          max={1}
          step={0.05}
          value={newRho}
          onChange={(e) => setNewRho(e.target.value)}
          style={{ width: 90 }}
        />
        <button type="button" className="btn btn-ghost" onClick={addOverride}>
          + Set Peril-Region Rho
        </button>
      </div>

      <div className="table-wrap">
        <table data-testid="peril-rho-table">
          <thead>
            <tr>
              <SortableTh column="regionPeril" sort={sort} onSort={(c) => setSort((cur) => toggleSort(cur, c))}>
                Region-Peril
              </SortableTh>
              <SortableTh column="rho" sort={sort} onSort={(c) => setSort((cur) => toggleSort(cur, c))} className="num">
                Copula Rho
              </SortableTh>
              <th>Rule</th>
              <th>Action</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 && (
              <tr>
                <td colSpan={4} className="empty-cell">
                  No per-peril-region overrides set. Overlapping perils use default rho ({defaultRho}); non-overlapping
                  perils map independently at 0.00.
                </td>
              </tr>
            )}
            {rows.map((row) => (
              <tr key={row.regionPeril}>
                <td style={{ fontFamily: 'var(--mono)' }}>{row.regionPeril}</td>
                <td className="num">
                  <input
                    type="number"
                    aria-label={`Rho for ${row.regionPeril}`}
                    min={0}
                    max={1}
                    step={0.05}
                    value={row.rho}
                    onChange={(e) => {
                      const val = Number(e.target.value);
                      if (Number.isFinite(val) && val >= 0 && val <= 1) {
                        setRhoMap((prev) => ({ ...prev, [row.regionPeril]: val }));
                        setSavedNotice('');
                      }
                    }}
                    style={{ width: 80 }}
                  />
                </td>
                <td style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  Overlapping peril-region override
                </td>
                <td>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => {
                      setRhoMap((prev) => {
                        const next = { ...prev };
                        delete next[row.regionPeril];
                        return next;
                      });
                      setSavedNotice('');
                    }}
                  >
                    Remove
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {ownYears.length > 0 && (
        <div className="warning-banner" style={{ marginTop: 8 }} data-testid="master-catalog-own-years">
          {ownYears[0].yearsNote} Tables: {ownYears.slice(0, 10).map((v) => v.simSetId).join(', ')}
          {ownYears.length > 10 ? ` and ${ownYears.length - 10} more` : ''}.
        </div>
      )}

      {saveMut.isError && (
        <div className="error-banner" style={{ marginTop: 8 }}>
          {saveMut.error instanceof Error ? saveMut.error.message : 'Could not save master catalogue settings.'}
        </div>
      )}
      {savedNotice && (
        <div className="success-banner" style={{ marginTop: 8 }} data-testid="master-catalog-saved">
          {savedNotice}
        </div>
      )}
      </>
      )}
    </div>
  );
}
