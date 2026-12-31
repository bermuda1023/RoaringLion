import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { apiUrl, fetchJson, postJson, putJson } from '../api/client';

export interface RegionDefinition {
  regionCode: string;
  label: string;
  country: string;
  areas: string[];
}

export interface RegionTaxonomyConfig {
  active: boolean;
  regions: RegionDefinition[];
  source: 'default' | 'saved';
  updatedAt: string;
  updatedBy: string;
  version: number;
}

interface PreviewItem {
  sourceKey: string;
  area: string;
  peril: string;
  mappedRegion: string;
  mappedRegionLabel: string;
  mappedRegionPeril: string;
  matchedRule: boolean;
}

interface PreviewResponse {
  active: boolean;
  items: PreviewItem[];
  groupedCounts: Record<string, number>;
}

function normCode(raw: string): string {
  return raw
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9_-]+/g, '-')
    .replace(/^-+|-+$/g, '');
}

export function RegionTaxonomyPanel() {
  const qc = useQueryClient();
  const taxQ = useQuery({
    queryKey: ['region-taxonomy'],
    queryFn: () => fetchJson<RegionTaxonomyConfig>('/api/settings/region-taxonomy'),
    refetchOnWindowFocus: false,
  });

  const [active, setActive] = useState(false);
  const [regions, setRegions] = useState<RegionDefinition[]>([]);
  const [dirty, setDirty] = useState(false);
  const [newCode, setNewCode] = useState('');
  const [newLabel, setNewLabel] = useState('');
  const [newCountry, setNewCountry] = useState('US');
  const [newAreas, setNewAreas] = useState('');
  const [areaDrafts, setAreaDrafts] = useState<Record<string, string>>({});
  const [previewInput, setPreviewInput] = useState('US-TX-WS, US-LA-WS, US-AL-WS, US-FL-WS, US-CA-EQ');
  const [previewResult, setPreviewResult] = useState<PreviewResponse | null>(null);
  const [csvOpen, setCsvOpen] = useState(false);
  const [csvText, setCsvText] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const d = taxQ.data;
    if (!d || dirty) return;
    setActive(Boolean(d.active));
    setRegions(d.regions ?? []);
  }, [taxQ.data, dirty]);

  const invalidateBookQueries = () => {
    qc.invalidateQueries({ queryKey: ['portfolio'] });
    qc.invalidateQueries({ queryKey: ['deal-analytics'] });
    qc.invalidateQueries({ queryKey: ['dagEval'] });
    qc.invalidateQueries({ queryKey: ['dagEvalModel'] });
    qc.invalidateQueries({ queryKey: ['model-yoy-ep'] });
    qc.invalidateQueries({ queryKey: ['layerPerilCatEl'] });
    qc.invalidateQueries({ queryKey: ['contractDossier'] });
    qc.invalidateQueries({ queryKey: ['contractLayers'] });
    qc.invalidateQueries({ queryKey: ['optimizerLayers'] });
    qc.invalidateQueries({ queryKey: ['optimizerCandidates'] });
    qc.invalidateQueries({ queryKey: ['contracts'] });
    qc.invalidateQueries({ queryKey: ['programmes'] });
    qc.invalidateQueries({ queryKey: ['simSets'] });
  };

  const handleExportCsv = async () => {
    try {
      const resp = await fetch(apiUrl('/api/settings/region-taxonomy/export'));
      if (!resp.ok) {
        throw new Error(`CSV export failed (HTTP ${resp.status})`);
      }
      const blob = await resp.blob();
      const objUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = objUrl;
      link.download = 'kraken-region-taxonomy.csv';
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(objUrl);
    } catch (err) {
      setError((err as Error).message);
    }
  };

  const saveMut = useMutation({
    mutationFn: () =>
      putJson<RegionTaxonomyConfig>('/api/settings/region-taxonomy', {
        active,
        regions,
      }),
    onSuccess: (saved) => {
      setDirty(false);
      qc.setQueryData(['region-taxonomy'], saved);
      invalidateBookQueries();
      setError(null);
      setNotice(
        saved.active
          ? `Region mapping saved and activated (v${saved.version}). Area/state loss files now aggregate into firm regions across rollups and Studio filters without re-running cat models.`
          : `Region mapping draft saved (v${saved.version}, currently inactive — raw area/state keys pass through unchanged).`,
      );
    },
    onError: (err: Error) => {
      setNotice(null);
      setError(err.message);
    },
  });

  const resetMut = useMutation({
    mutationFn: () => postJson<RegionTaxonomyConfig>('/api/settings/region-taxonomy/reset', {}),
    onSuccess: (resetCfg) => {
      setDirty(false);
      qc.setQueryData(['region-taxonomy'], resetCfg);
      setActive(resetCfg.active);
      setRegions(resetCfg.regions);
      invalidateBookQueries();
      setError(null);
      setNotice('Region mapping reset to starter default template (inactive).');
    },
    onError: (err: Error) => setError(err.message),
  });

  const previewMut = useMutation({
    mutationFn: () => {
      const keys = previewInput
        .split(/[\n,;]+/)
        .map((k) => k.trim())
        .filter(Boolean);
      return postJson<PreviewResponse>('/api/settings/region-taxonomy/preview', {
        keys,
        active,
        regions,
      });
    },
    onSuccess: (res) => {
      setError(null);
      setPreviewResult(res);
    },
    onError: (err: Error) => setError(err.message),
  });

  const importMut = useMutation({
    mutationFn: () =>
      postJson<{ regions: RegionDefinition[]; count: number }>('/api/settings/region-taxonomy/import', {
        csvText,
        save: false,
      }),
    onSuccess: (res) => {
      setDirty(true);
      setRegions(res.regions);
      setCsvOpen(false);
      setCsvText('');
      setError(null);
      setNotice(`Imported ${res.count} firm regions from CSV into editor. Review and click Save Region Mapping to persist.`);
    },
    onError: (err: Error) => setError(err.message),
  });

  const addRegion = () => {
    const code = normCode(newCode);
    if (!code) {
      setError('Enter a region code such as US-GULF.');
      return;
    }
    if (regions.some((r) => r.regionCode === code)) {
      setError(`Region code ${code} already exists.`);
      return;
    }
    const parsedAreas = newAreas
      .split(/[,;|\s]+/)
      .map(normCode)
      .filter(Boolean);
    setDirty(true);
    setRegions([
      ...regions,
      {
        regionCode: code,
        label: newLabel.trim() || code,
        country: normCode(newCountry),
        areas: Array.from(new Set(parsedAreas)),
      },
    ]);
    setNewCode('');
    setNewLabel('');
    setNewAreas('');
    setError(null);
  };

  const addAreasToRegion = (regionCode: string) => {
    const raw = areaDrafts[regionCode] ?? '';
    const incoming = raw
      .split(/[,;|\s]+/)
      .map(normCode)
      .filter(Boolean);
    if (!incoming.length) return;
    setDirty(true);
    setRegions((prev) =>
      prev.map((r) =>
        r.regionCode === regionCode
          ? { ...r, areas: Array.from(new Set([...r.areas, ...incoming])) }
          : r,
      ),
    );
    setAreaDrafts((prev) => ({ ...prev, [regionCode]: '' }));
    setError(null);
  };

  const removeArea = (regionCode: string, area: string) => {
    setDirty(true);
    setRegions((prev) =>
      prev.map((r) =>
        r.regionCode === regionCode
          ? { ...r, areas: r.areas.filter((a) => a !== area) }
          : r,
      ),
    );
  };

  const deleteRegion = (regionCode: string) => {
    setDirty(true);
    setRegions((prev) => prev.filter((r) => r.regionCode !== regionCode));
  };

  return (
    <section data-testid="region-taxonomy-panel" style={{ display: 'grid', gap: 14, marginTop: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div style={{ fontSize: 12.5, color: 'var(--text-muted)', maxWidth: 680 }}>
          Map native cat-model State / Area / CRESTA codes (e.g. <code>US-TX</code>, <code>US-LA</code>, <code>US-AL</code>) into your firm&apos;s Risk Committee regions (e.g. <code>US-GULF</code>). Raw area-level files stay untouched on disk so you can re-bucket anytime with zero cat-model reruns, while multi-state storms under the same EventID sum cleanly into one regional occurrence.
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-ghost" onClick={handleExportCsv}>
            Export CSV
          </button>
          <button type="button" className="btn btn-ghost" onClick={() => setCsvOpen((v) => !v)}>
            {csvOpen ? 'Close CSV Import' : 'Import CSV'}
          </button>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={resetMut.isPending}
            onClick={() => resetMut.mutate()}
          >
            Reset Defaults
          </button>
          <button
            type="button"
            className="btn"
            disabled={saveMut.isPending}
            onClick={() => saveMut.mutate()}
            data-testid="save-region-taxonomy-btn"
          >
            {saveMut.isPending ? 'Saving…' : 'Save Region Mapping'}
          </button>
        </div>
      </div>

      {notice && <div className="success-banner">{notice}</div>}
      {error && <div className="error-banner">{error}</div>}

      <div
        className="card"
        style={{
          padding: 12,
          border: '1px solid var(--border-strong)',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div>
          <div style={{ fontWeight: 700, fontSize: 13 }}>
            Apply Firm Region Mapping on Portfolio Rollups &amp; Structuring Studio Filters
          </div>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            Status:{' '}
            <strong>{active ? 'ACTIVE' : 'INACTIVE (Raw Area/State Keys)'}</strong>
            {taxQ.data?.source === 'saved' && taxQ.data.updatedAt
              ? ` · Saved v${taxQ.data.version} by ${taxQ.data.updatedBy || 'desk'} (${taxQ.data.updatedAt})`
              : ' · Starter template'}
          </div>
        </div>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 12.5, fontWeight: 600, cursor: 'pointer' }}>
          <input
            type="checkbox"
            checked={active}
            onChange={(e) => {
              setDirty(true);
              setActive(e.target.checked);
            }}
            data-testid="region-taxonomy-active-toggle"
          />
          Activate Region Mapping
        </label>
      </div>

      {csvOpen && (
        <div className="card" style={{ display: 'grid', gap: 8 }}>
          <div className="card-title">
            <span>Import Region Mapping CSV</span>
          </div>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            Columns: <code>region_code,label,country,area</code> (or <code>area,region,label</code>). Each area may belong to at most one firm region.
          </div>
          <textarea
            rows={5}
            value={csvText}
            onChange={(e) => setCsvText(e.target.value)}
            placeholder={'region_code,label,country,area\nUS-GULF,US Gulf,US,US-TX\nUS-GULF,US Gulf,US,US-LA\nUS-GULF,US Gulf,US,US-AL'}
            style={{ fontFamily: 'var(--mono)', fontSize: 12 }}
          />
          <div>
            <button
              type="button"
              className="btn"
              disabled={!csvText.trim() || importMut.isPending}
              onClick={() => importMut.mutate()}
            >
              {importMut.isPending ? 'Parsing…' : 'Load CSV into Editor'}
            </button>
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-title">
          <span>Firm Region Definitions ({regions.length})</span>
        </div>
        <div style={{ display: 'grid', gap: 8 }}>
          {regions.map((r) => (
            <div
              key={r.regionCode}
              data-testid={`region-row-${r.regionCode}`}
              style={{
                border: '1px solid var(--border)',
                borderRadius: 6,
                padding: '10px 12px',
                display: 'grid',
                gap: 8,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span className="badge" style={{ fontFamily: 'var(--mono)', fontWeight: 700 }}>{r.regionCode}</span>
                  <input
                    type="text"
                    aria-label={`Label for ${r.regionCode}`}
                    value={r.label}
                    onChange={(e) => {
                      setDirty(true);
                      setRegions((prev) =>
                        prev.map((item) => (item.regionCode === r.regionCode ? { ...item, label: e.target.value } : item)),
                      );
                    }}
                    style={{ width: 190, fontSize: 12.5 }}
                  />
                  {r.country && (
                    <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Country: {r.country}</span>
                  )}
                </div>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => deleteRegion(r.regionCode)}
                  style={{ fontSize: 11.5 }}
                >
                  Remove Region
                </button>
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                {r.areas.map((a) => (
                  <span
                    key={a}
                    className="badge"
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 5, fontFamily: 'var(--mono)', fontSize: 11 }}
                  >
                    {a}
                    <button
                      type="button"
                      aria-label={`Remove ${a} from ${r.regionCode}`}
                      onClick={() => removeArea(r.regionCode, a)}
                      style={{
                        border: 'none',
                        background: 'transparent',
                        color: 'inherit',
                        cursor: 'pointer',
                        padding: 0,
                        lineHeight: 1,
                        fontWeight: 700,
                      }}
                    >
                      ×
                    </button>
                  </span>
                ))}
                <input
                  type="text"
                  aria-label={`Add areas to ${r.regionCode}`}
                  value={areaDrafts[r.regionCode] ?? ''}
                  onChange={(e) => setAreaDrafts((prev) => ({ ...prev, [r.regionCode]: e.target.value }))}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      addAreasToRegion(r.regionCode);
                    }
                  }}
                  placeholder="Add area e.g. US-MS"
                  style={{ width: 145, fontSize: 11.5 }}
                />
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => addAreasToRegion(r.regionCode)}
                  style={{ fontSize: 11.5, padding: '3px 8px' }}
                >
                  + Area
                </button>
              </div>
            </div>
          ))}
        </div>

        <div
          style={{
            marginTop: 12,
            paddingTop: 12,
            borderTop: '1px solid var(--border)',
            display: 'flex',
            flexWrap: 'wrap',
            gap: 8,
            alignItems: 'flex-end',
          }}
        >
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>New Region Code</span>
            <input
              type="text"
              aria-label="New region code"
              value={newCode}
              onChange={(e) => setNewCode(e.target.value)}
              placeholder="e.g. US-GULF-WEST"
              style={{ width: 150 }}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Display Label</span>
            <input
              type="text"
              aria-label="New region label"
              value={newLabel}
              onChange={(e) => setNewLabel(e.target.value)}
              placeholder="e.g. Western Gulf"
              style={{ width: 160 }}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Country</span>
            <input
              type="text"
              aria-label="New region country"
              value={newCountry}
              onChange={(e) => setNewCountry(e.target.value)}
              placeholder="US"
              style={{ width: 65 }}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, flex: '1 1 200px' }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Member States / Areas (comma-separated)</span>
            <input
              type="text"
              aria-label="New region areas"
              value={newAreas}
              onChange={(e) => setNewAreas(e.target.value)}
              placeholder="US-TX, US-LA, US-AL"
            />
          </label>
          <button type="button" className="btn btn-ghost" onClick={addRegion} data-testid="add-region-btn">
            + Add Region
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Test Area → Region Mapping Preview</span>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={previewMut.isPending}
            onClick={() => previewMut.mutate()}
            data-testid="preview-region-mapping-btn"
          >
            {previewMut.isPending ? 'Testing…' : 'Preview Mapping'}
          </button>
        </div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <input
            type="text"
            aria-label="Sample area peril keys"
            value={previewInput}
            onChange={(e) => setPreviewInput(e.target.value)}
            style={{ flex: '1 1 320px', fontFamily: 'var(--mono)', fontSize: 12 }}
          />
        </div>
        {previewResult && (
          <div style={{ marginTop: 10 }}>
            <div className="table-wrap">
              <table className="dense-table">
                <thead>
                  <tr>
                    <th>Raw Area-Peril</th>
                    <th>Mapped Firm Region</th>
                    <th>Mapped Region-Peril</th>
                    <th>Rule Match</th>
                  </tr>
                </thead>
                <tbody>
                  {previewResult.items.map((it, idx) => (
                    <tr key={`${it.sourceKey}-${idx}`}>
                      <td style={{ fontFamily: 'var(--mono)' }}>{it.sourceKey}</td>
                      <td>
                        <strong>{it.mappedRegion}</strong> ({it.mappedRegionLabel})
                      </td>
                      <td style={{ fontFamily: 'var(--mono)', color: 'var(--teal)' }}>{it.mappedRegionPeril}</td>
                      <td>{it.matchedRule ? 'Matched' : 'Passthrough (unmapped)'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
