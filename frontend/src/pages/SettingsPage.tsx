import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { fetchJson, postJson, putJson } from '../api/client';
import { SortableTh } from '../components/SortableTh';
import { RegionTaxonomyPanel } from '../components/RegionTaxonomyPanel';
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
import '../styles/ask-kraken.css';

export type SettingsSection = 'directory' | 'ai' | 'fund' | 'cat-models' | 'regions';

function normalizeSection(raw: string | null | undefined): SettingsSection {
  if (raw === 'fund' || raw === 'ai' || raw === 'directory' || raw === 'cat-models' || raw === 'regions') return raw;
  return 'directory';
}

function newId(prefix: string): string {
  const cryptoApi = globalThis.crypto;
  const suffix = cryptoApi?.randomUUID?.().replace(/-/g, '').slice(0, 12) ?? `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  return `${prefix}-${suffix}`;
}

export function SettingsPage({
  onBack,
  initialSection,
}: {
  onBack: () => void;
  initialSection?: SettingsSection | null;
}) {
  const [section, setSection] = useState<SettingsSection>(() => normalizeSection(initialSection));
  useEffect(() => {
    if (initialSection) setSection(normalizeSection(initialSection));
  }, [initialSection]);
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
        <button
          type="button"
          role="tab"
          aria-selected={section === 'cat-models'}
          onClick={() => setSection('cat-models')}
          data-testid="settings-tab-cat-models"
        >
          Cat Model Connections
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={section === 'regions'}
          onClick={() => setSection('regions')}
          data-testid="settings-tab-regions"
        >
          Region Mapping
        </button>
      </div>
      {section === 'directory' ? <DirectorySettingsPanel /> : null}
      {section === 'ai' ? <AiSettingsPage embedded onBack={onBack} /> : null}
      {section === 'fund' ? <FundAssumptionsPanel /> : null}
      {section === 'cat-models' ? <CatModelConnectionsPanel /> : null}
      {section === 'regions' ? <RegionTaxonomyPanel /> : null}
    </div>
  );
}

interface CatModelConnectionsData {
  airHost: string;
  airEndpointPath: string;
  airReEndpointPath: string;
  airAuthMode: 'NTLM' | 'BASIC' | 'TOKEN';
  airUsername: string;
  airHasPassword: boolean;
  airLicenseUid: string;
  airBusinessUnitSid: number;
  airSqlInstanceSid: number;
  airVerifySsl: boolean;
  airSqlServerUri: string;
  airLiveConfigured: boolean;
  synergyTokenUrl: string;
  synergyClientId: string;
  synergyHasClientSecret: boolean;
  synergyScope: string;
  synergyLiveConfigured: boolean;
  rmsBaseUrl: string;
  rmsTenant: string;
  rmsAuthMode: 'API_KEY' | 'OAUTH2';
  rmsClientId: string;
  rmsHasApiKey: boolean;
  rmsLiveConfigured: boolean;
  rmsRdmHost?: string;
  rmsRdmDatabase?: string;
  rmsRdmAuthMode?: 'SQL_LOGIN' | 'KERBEROS_AD';
  rmsRdmUsername?: string;
  rmsRdmHasPassword?: boolean;
  rmsRdmDriver?: string;
  rmsRdmEncrypt?: boolean;
  rmsRdmTrustServerCert?: boolean;
  rmsRdmDefaultPerspective?: 'GU' | 'GR' | 'RL' | 'RP' | 'PF' | 'SS';
  rmsRdmDefaultGranularity?: 'AREA' | 'STATE' | 'CRESTA' | 'PORTFOLIO';
  rmsRdmSchemaOverrides?: Record<string, string>;
  rmsRdmLiveConfigured?: boolean;
  primaryRollupVendor?: 'RMS' | 'AIR';
  defaultExposureSource?: 'RMS' | 'AIR';
  updatedAt: string;
}

function CatModelConnectionsPanel() {
  const qc = useQueryClient();
  const connQ = useQuery({
    queryKey: ['cat-model-connections'],
    queryFn: () => fetchJson<CatModelConnectionsData>('/api/settings/cat-model-connections'),
  });

  const [airHost, setAirHost] = useState('');
  const [airEndpointPath, setAirEndpointPath] = useState('/FEP/AirServiceFacade.svc');
  const [airReEndpointPath, setAirReEndpointPath] = useState('/FEP/VeriskServiceFacade.svc');
  const [airAuthMode, setAirAuthMode] = useState<'NTLM' | 'BASIC' | 'TOKEN'>('NTLM');
  const [airUsername, setAirUsername] = useState('');
  const [airPassword, setAirPassword] = useState('');
  const [airLicenseUid, setAirLicenseUid] = useState('');
  const [airBusinessUnitSid, setAirBusinessUnitSid] = useState('1');
  const [airSqlInstanceSid, setAirSqlInstanceSid] = useState('1');
  const [airVerifySsl, setAirVerifySsl] = useState(true);
  const [airSqlServerUri, setAirSqlServerUri] = useState('');

  const [synergyTokenUrl, setSynergyTokenUrl] = useState('');
  const [synergyClientId, setSynergyClientId] = useState('');
  const [synergyClientSecret, setSynergyClientSecret] = useState('');
  const [synergyScope, setSynergyScope] = useState('');

  const [rmsBaseUrl, setRmsBaseUrl] = useState('');
  const [rmsTenant, setRmsTenant] = useState('');
  const [rmsAuthMode, setRmsAuthMode] = useState<'API_KEY' | 'OAUTH2'>('API_KEY');
  const [rmsClientId, setRmsClientId] = useState('');
  const [rmsApiKey, setRmsApiKey] = useState('');
  const [rmsRdmHost, setRmsRdmHost] = useState('');
  const [rmsRdmDatabase, setRmsRdmDatabase] = useState('');
  const [rmsRdmAuthMode, setRmsRdmAuthMode] = useState<'SQL_LOGIN' | 'KERBEROS_AD'>('KERBEROS_AD');
  const [rmsRdmUsername, setRmsRdmUsername] = useState('');
  const [rmsRdmPassword, setRmsRdmPassword] = useState('');
  const [rmsRdmDriver, setRmsRdmDriver] = useState('ODBC Driver 18 for SQL Server');
  const [rmsRdmEncrypt, setRmsRdmEncrypt] = useState(true);
  const [rmsRdmTrustServerCert, setRmsRdmTrustServerCert] = useState(false);
  const [rmsRdmDefaultPerspective, setRmsRdmDefaultPerspective] = useState<'GU' | 'GR' | 'RL' | 'RP' | 'PF' | 'SS'>('RL');
  const [rmsRdmDefaultGranularity, setRmsRdmDefaultGranularity] = useState<'AREA' | 'STATE' | 'CRESTA' | 'PORTFOLIO'>('STATE');
  const [rmsRdmEltTable, setRmsRdmEltTable] = useState('');
  const [rmsRdmPltTable, setRmsRdmPltTable] = useState('');
  const [rmsRdmRateTable, setRmsRdmRateTable] = useState('');
  const [rmsRdmAreaCol, setRmsRdmAreaCol] = useState('');
  const [rmsRdmExtraOverrides, setRmsRdmExtraOverrides] = useState<Record<string, string>>({});
  const [rdmPullAnalysisId, setRdmPullAnalysisId] = useState('');
  const [rdmPullName, setRdmPullName] = useState('');
  const [rdmPullPeril, setRdmPullPeril] = useState<'EQ' | 'WS' | 'CS' | 'WT' | 'WF'>('EQ');
  const [rdmPullTableKind, setRdmPullTableKind] = useState<'ELT' | 'PLT'>('ELT');
  const [rdmPullReconcileAll, setRdmPullReconcileAll] = useState(false);
  const [rdmPullResult, setRdmPullResult] = useState<Record<string, unknown> | null>(null);
  const [primaryRollupVendor, setPrimaryRollupVendor] = useState<'RMS' | 'AIR'>('RMS');
  const [defaultExposureSource, setDefaultExposureSource] = useState<'RMS' | 'AIR'>('RMS');

  const [notice, setNotice] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<{
    target: string;
    ok: boolean;
    mode: string;
    message: string;
    detail?: string;
  } | null>(null);

  useEffect(() => {
    const d = connQ.data;
    if (!d) return;
    setAirHost(d.airHost || '');
    setAirEndpointPath(d.airEndpointPath || '/FEP/AirServiceFacade.svc');
    setAirReEndpointPath(d.airReEndpointPath || '/FEP/VeriskServiceFacade.svc');
    setAirAuthMode(d.airAuthMode || 'NTLM');
    setAirUsername(d.airUsername || '');
    setAirLicenseUid(d.airLicenseUid || '');
    setAirBusinessUnitSid(String(d.airBusinessUnitSid || 1));
    setAirSqlInstanceSid(String(d.airSqlInstanceSid || 1));
    setAirVerifySsl(d.airVerifySsl ?? true);
    setAirSqlServerUri(d.airSqlServerUri || '');
    setSynergyTokenUrl(d.synergyTokenUrl || '');
    setSynergyClientId(d.synergyClientId || '');
    setSynergyScope(d.synergyScope || '');
    setRmsBaseUrl(d.rmsBaseUrl || '');
    setRmsTenant(d.rmsTenant || '');
    setRmsAuthMode(d.rmsAuthMode || 'API_KEY');
    setRmsClientId(d.rmsClientId || '');
    setRmsRdmHost(d.rmsRdmHost || '');
    setRmsRdmDatabase(d.rmsRdmDatabase || '');
    setRmsRdmAuthMode(d.rmsRdmAuthMode === 'SQL_LOGIN' ? 'SQL_LOGIN' : 'KERBEROS_AD');
    setRmsRdmUsername(d.rmsRdmUsername || '');
    setRmsRdmDriver(d.rmsRdmDriver || 'ODBC Driver 18 for SQL Server');
    setRmsRdmEncrypt(d.rmsRdmEncrypt ?? true);
    setRmsRdmTrustServerCert(d.rmsRdmTrustServerCert ?? false);
    setRmsRdmDefaultPerspective(d.rmsRdmDefaultPerspective || 'RL');
    setRmsRdmDefaultGranularity(d.rmsRdmDefaultGranularity || 'STATE');
    const ov = d.rmsRdmSchemaOverrides || {};
    setRmsRdmEltTable(ov.eltTable || ov.elt_table || '');
    setRmsRdmPltTable(ov.pltTable || ov.plt_table || '');
    setRmsRdmRateTable(ov.eventRateTable || ov.event_rate_table || '');
    setRmsRdmAreaCol(ov.areaCol || ov.area_col || '');
    const uiKeys = new Set([
      'eltTable',
      'elt_table',
      'pltTable',
      'plt_table',
      'eventRateTable',
      'event_rate_table',
      'areaCol',
      'area_col',
    ]);
    setRmsRdmExtraOverrides(
      Object.fromEntries(Object.entries(ov).filter(([k, v]) => !uiKeys.has(k) && Boolean(v))),
    );
    setPrimaryRollupVendor(d.primaryRollupVendor === 'AIR' ? 'AIR' : 'RMS');
    setDefaultExposureSource(d.defaultExposureSource === 'AIR' ? 'AIR' : 'RMS');
  }, [connQ.data]);

  const saveMut = useMutation({
    mutationFn: () =>
      putJson<CatModelConnectionsData>('/api/settings/cat-model-connections', {
        airHost,
        airEndpointPath,
        airReEndpointPath,
        airAuthMode,
        airUsername,
        airPassword: airPassword || null,
        airLicenseUid,
        airBusinessUnitSid: Number(airBusinessUnitSid) || 1,
        airSqlInstanceSid: Number(airSqlInstanceSid) || 1,
        airVerifySsl,
        airSqlServerUri,
        synergyTokenUrl,
        synergyClientId,
        synergyClientSecret: synergyClientSecret || null,
        synergyScope,
        rmsBaseUrl,
        rmsTenant,
        rmsAuthMode,
        rmsClientId,
        rmsApiKey: rmsApiKey || null,
        rmsRdmHost,
        rmsRdmDatabase,
        rmsRdmAuthMode,
        rmsRdmUsername,
        rmsRdmPassword: rmsRdmPassword || null,
        rmsRdmDriver,
        rmsRdmEncrypt,
        rmsRdmTrustServerCert,
        rmsRdmDefaultPerspective,
        rmsRdmDefaultGranularity,
        rmsRdmSchemaOverrides: {
          ...rmsRdmExtraOverrides,
          ...Object.fromEntries(
            [
              ['eltTable', rmsRdmEltTable.trim()],
              ['pltTable', rmsRdmPltTable.trim()],
              ['eventRateTable', rmsRdmRateTable.trim()],
              ['areaCol', rmsRdmAreaCol.trim()],
            ].filter(([, v]) => Boolean(v)),
          ),
        },
        primaryRollupVendor,
        defaultExposureSource,
      }),
    onSuccess: (saved) => {
      qc.setQueryData(['cat-model-connections'], saved);
      qc.invalidateQueries({ queryKey: ['masterCatalog'] });
      qc.invalidateQueries({ queryKey: ['master-catalog'] });
      qc.invalidateQueries({ queryKey: ['programmes'] });
      qc.invalidateQueries({ queryKey: ['contracts'] });
      qc.invalidateQueries({ queryKey: ['dagEval'] });
      qc.invalidateQueries({ queryKey: ['dagEvalModel'] });
      qc.invalidateQueries({ queryKey: ['layerPerilCatEl'] });
      qc.invalidateQueries({ queryKey: ['deal-analytics'] });
      qc.invalidateQueries({ queryKey: ['portfolio'] });
      qc.invalidateQueries({ queryKey: ['exposure'] });
      qc.invalidateQueries({ queryKey: ['exposureDetail'] });
      qc.invalidateQueries({ queryKey: ['exposurePortfolio'] });
      qc.invalidateQueries({ queryKey: ['exposureCompareSources'] });
      qc.invalidateQueries({ queryKey: ['drawnShapeTiv'] });
      qc.invalidateQueries({ queryKey: ['wfRadiusClause'] });
      qc.invalidateQueries({ queryKey: ['contractDossier'] });
      setAirPassword('');
      setSynergyClientSecret('');
      setRmsApiKey('');
      setRmsRdmPassword('');
      setNotice('Cat model connection settings saved to database. Secrets are stored write-only and masked.');
    },
  });

  const testMut = useMutation({
    mutationFn: (target: 'AIR_TOUCHSTONE' | 'AIR_SYNERGY' | 'RMS_IRP' | 'RMS_RDM') =>
      postJson<{ target: string; ok: boolean; mode: string; message: string; detail?: string }>(
        '/api/settings/cat-model-connections/test',
        { target },
      ),
    onSuccess: (res) => setTestResult(res),
  });

  const rdmPullMut = useMutation({
    mutationFn: (dryRun: boolean) =>
      postJson<Record<string, unknown>>('/api/cat-models/rdm/pull', {
        analysisId: Number(rdmPullAnalysisId) || 0,
        name: rdmPullName.trim(),
        peril: rdmPullPeril,
        perspective: rmsRdmDefaultPerspective,
        tableKind: rdmPullTableKind,
        granularity: rmsRdmDefaultGranularity,
        reconcileAreaToAll: rdmPullReconcileAll,
        dryRun,
      }),
    onSuccess: (res) => {
      setRdmPullResult(res);
      if (res.mode === 'live') {
        qc.invalidateQueries({ queryKey: ['simSets'] });
        qc.invalidateQueries({ queryKey: ['sim-sets'] });
      }
    },
  });

  const d = connQ.data;

  return (
    <section data-testid="cat-model-connections-panel" style={{ display: 'grid', gap: 14, marginTop: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
        <div style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>
          Configure live API credentials for Verisk AIR Touchstone v13, Verisk Synergy Studio (Cloud REST), and Moody&apos;s RMS IRP. Leave blank to run in deterministic local simulation mode.
        </div>
        <button
          type="button"
          className="btn"
          disabled={saveMut.isPending}
          onClick={() => {
            setNotice(null);
            saveMut.mutate();
          }}
          data-testid="save-cat-model-connections-btn"
        >
          {saveMut.isPending ? 'Saving…' : 'Save Connections'}
        </button>
      </div>

      {notice && <div className="success-banner">{notice}</div>}
      {saveMut.isError && <div className="error-banner">{String((saveMut.error as Error).message)}</div>}
      {testResult && (
        <div className={testResult.ok ? 'success-banner' : 'error-banner'}>
          <strong>[{testResult.target} · {testResult.mode.toUpperCase()}]</strong> {testResult.message}
          {testResult.detail ? <div style={{ fontSize: 11, marginTop: 3 }}>{testResult.detail}</div> : null}
        </div>
      )}

      <div
        className="card"
        style={{
          padding: 12,
          border: '1px solid var(--border-strong)',
          background: 'var(--surface)',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div style={{ maxWidth: 620 }}>
          <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 2 }}>
            Primary Portfolio Rollup Model (Book Rollup, Unadjusted View &amp; Tail Optimization)
          </div>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            Sets the firm-wide primary vendor model (<code>RMS</code> or <code>AIR</code>) used for portfolio roll-ups,
            unadjusted-view metrics, and tail optimization. When a deal has both AIR and RMS ticked in Structuring Studio,
            the unadjusted view and portfolio trial rollup use this primary model, while the adjusted view expected loss
            and expected profit use each deal&apos;s per-layer AIR/RMS Experience Mix weights.
          </div>
        </div>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, minWidth: 210 }}>
          <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Primary Rollup Model</span>
          <select
            aria-label="Primary portfolio rollup model"
            data-testid="primary-rollup-vendor-select"
            value={primaryRollupVendor}
            onChange={(e) => setPrimaryRollupVendor(e.target.value === 'AIR' ? 'AIR' : 'RMS')}
          >
            <option value="RMS">Moody&apos;s RMS (Primary Rollup)</option>
            <option value="AIR">Verisk AIR Touchstone (Primary Rollup)</option>
          </select>
        </label>
      </div>

      <div
        className="card"
        style={{
          padding: 12,
          border: '1px solid var(--border-strong)',
          background: 'var(--surface)',
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 12,
        }}
      >
        <div style={{ maxWidth: 620 }}>
          <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 2 }}>
            Default Exposure Database (When Both RMS EDM &amp; AIR CEDE Are Selected)
          </div>
          <div style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>
            When a programme&apos;s Loss Source node has both an RMS EDM run and an AIR CEDE run ticked for the same peril,
            Exposure &amp; Map and the Programs dossier use this vendor&apos;s database by default so TIV is never double-counted.
          </div>
        </div>
        <label style={{ display: 'flex', flexDirection: 'column', gap: 3, minWidth: 210 }}>
          <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Preferred Exposure Source</span>
          <select
            aria-label="Default exposure database"
            data-testid="default-exposure-source-select"
            value={defaultExposureSource}
            onChange={(e) => setDefaultExposureSource(e.target.value === 'AIR' ? 'AIR' : 'RMS')}
          >
            <option value="RMS">Moody&apos;s RMS EDM (Default)</option>
            <option value="AIR">Verisk AIR CEDE (Touchstone)</option>
          </select>
        </label>
      </div>

      {/* 1. Verisk AIR Touchstone v13 (WCF SOAP + SQL) */}
      <div className="card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>Verisk AIR Touchstone v13 &amp; Touchstone Re (WCF SOAP)</span>
            <span className="badge" style={{ fontSize: 11 }}>
              {d?.airLiveConfigured ? 'LIVE CONFIGURED' : 'MOCK MODE'}
            </span>
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={testMut.isPending}
            onClick={() => testMut.mutate('AIR_TOUCHSTONE')}
          >
            Test Touchstone Connection
          </button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10, fontSize: 12 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Touchstone Server Host</span>
            <input
              type="text"
              value={airHost}
              onChange={(e) => setAirHost(e.target.value)}
              placeholder="e.g. https://touchstone.company.internal"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Auth Mode</span>
            <select value={airAuthMode} onChange={(e) => setAirAuthMode(e.target.value as 'NTLM' | 'BASIC' | 'TOKEN')}>
              <option value="NTLM">Windows AD / NTLM Service Account</option>
              <option value="BASIC">Basic Auth over HTTPS</option>
              <option value="TOKEN">Token / Certificate</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Service Account Username</span>
            <input
              type="text"
              value={airUsername}
              onChange={(e) => setAirUsername(e.target.value)}
              placeholder="e.g. DOMAIN\\svc_kraken"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Service Password {d?.airHasPassword ? '(Saved — leave blank to keep)' : ''}
            </span>
            <input
              type="password"
              value={airPassword}
              onChange={(e) => setAirPassword(e.target.value)}
              placeholder={d?.airHasPassword ? '••••••••••••' : 'Enter service account password'}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Touchstone License UID</span>
            <input
              type="text"
              value={airLicenseUid}
              onChange={(e) => setAirLicenseUid(e.target.value)}
              placeholder="Optional LicenseUid GUID"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>BusinessUnitSid / SqlInstanceSid</span>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                type="number"
                min={1}
                value={airBusinessUnitSid}
                onChange={(e) => setAirBusinessUnitSid(e.target.value)}
                style={{ width: '50%' }}
                aria-label="BusinessUnitSid"
              />
              <input
                type="number"
                min={1}
                value={airSqlInstanceSid}
                onChange={(e) => setAirSqlInstanceSid(e.target.value)}
                style={{ width: '50%' }}
                aria-label="SqlInstanceSid"
              />
            </div>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Touchstone WCF Path</span>
            <input type="text" value={airEndpointPath} onChange={(e) => setAirEndpointPath(e.target.value)} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Touchstone Re WCF Path</span>
            <input type="text" value={airReEndpointPath} onChange={(e) => setAirReEndpointPath(e.target.value)} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3, gridColumn: '1 / -1' }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Optional Read-Only SQL Server URI (Fast Bulk CEDE &amp; YELT Extraction)
            </span>
            <input
              type="text"
              value={airSqlServerUri}
              onChange={(e) => setAirSqlServerUri(e.target.value)}
              placeholder="e.g. mssql+pyodbc://svc_ro@sql-air.company.internal/AIRExposure?driver=ODBC+Driver+18+for+SQL+Server"
            />
          </label>
        </div>
        <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, marginTop: 10, fontSize: 12 }}>
          <input type="checkbox" checked={airVerifySsl} onChange={(e) => setAirVerifySsl(e.target.checked)} />
          Verify TLS / SSL Certificate
        </label>
      </div>

      {/* 2. Verisk Synergy Studio (Cloud REST · OAuth 2.0) */}
      <div className="card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>Verisk Synergy Studio (Cloud REST · OAuth 2.0)</span>
            <span className="badge" style={{ fontSize: 11 }}>
              {d?.synergyLiveConfigured ? 'LIVE CONFIGURED' : 'NOT CONFIGURED'}
            </span>
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={testMut.isPending}
            onClick={() => testMut.mutate('AIR_SYNERGY')}
          >
            Test Synergy OAuth2
          </button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10, fontSize: 12 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>OAuth 2.0 Token URL</span>
            <input
              type="text"
              value={synergyTokenUrl}
              onChange={(e) => setSynergyTokenUrl(e.target.value)}
              placeholder="https://apicatalog.verisk.com/oauth2/token"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Client ID</span>
            <input type="text" value={synergyClientId} onChange={(e) => setSynergyClientId(e.target.value)} />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              Client Secret {d?.synergyHasClientSecret ? '(Saved — leave blank to keep)' : ''}
            </span>
            <input
              type="password"
              value={synergyClientSecret}
              onChange={(e) => setSynergyClientSecret(e.target.value)}
              placeholder={d?.synergyHasClientSecret ? '••••••••••••' : 'Paste OAuth2 client secret'}
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Scope (optional)</span>
            <input type="text" value={synergyScope} onChange={(e) => setSynergyScope(e.target.value)} />
          </label>
        </div>
      </div>

      {/* 3. Moody's RMS IRP */}
      <div className="card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>Moody&apos;s RMS Intelligent Risk Platform (IRP)</span>
            <span className="badge" style={{ fontSize: 11 }}>
              {d?.rmsLiveConfigured ? 'LIVE CONFIGURED' : 'MOCK MODE'}
            </span>
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={testMut.isPending}
            onClick={() => testMut.mutate('RMS_IRP')}
          >
            Test RMS Connection
          </button>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10, fontSize: 12 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>RMS IRP Base URL</span>
            <input
              type="text"
              value={rmsBaseUrl}
              onChange={(e) => setRmsBaseUrl(e.target.value)}
              placeholder="e.g. https://api-euw1.rms-ppe.com"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Tenant / Region</span>
            <input type="text" value={rmsTenant} onChange={(e) => setRmsTenant(e.target.value)} placeholder="e.g. us-east-1" />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Auth Mode</span>
            <select value={rmsAuthMode} onChange={(e) => setRmsAuthMode(e.target.value as 'API_KEY' | 'OAUTH2')}>
              <option value="API_KEY">API Key / Bearer Token</option>
              <option value="OAUTH2">OAuth 2.0 Client Credentials</option>
            </select>
          </label>
          {rmsAuthMode === 'OAUTH2' && (
            <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>OAuth 2.0 Client ID</span>
              <input
                type="text"
                aria-label="RMS OAuth 2.0 Client ID"
                value={rmsClientId}
                onChange={(e) => setRmsClientId(e.target.value)}
                placeholder="Paste RMS IRP Client ID"
              />
            </label>
          )}
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
              API Key / Secret {d?.rmsHasApiKey ? '(Saved — leave blank to keep)' : ''}
            </span>
            <input
              type="password"
              value={rmsApiKey}
              onChange={(e) => setRmsApiKey(e.target.value)}
              placeholder={d?.rmsHasApiKey ? '••••••••••••' : 'Paste RMS API key'}
            />
          </label>
        </div>
      </div>

      {/* 4. Moody's RMS RDM (Results Database — Direct SQL Server Pull) */}
      <div className="card" data-testid="rms-rdm-card">
        <div className="card-title" style={{ flexWrap: 'wrap', gap: 8 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span>Moody&apos;s RMS RDM (Results Database · Direct SQL Pull)</span>
            <span className="badge" style={{ fontSize: 11 }}>
              {d?.rmsRdmLiveConfigured ? 'LIVE CONFIGURED' : 'SCHEMA READY'}
            </span>
          </div>
          <button
            type="button"
            className="btn btn-ghost"
            disabled={testMut.isPending}
            onClick={() => testMut.mutate('RMS_RDM')}
          >
            Test RDM Connection
          </button>
        </div>
        <div style={{ fontSize: 11.5, color: 'var(--text-muted)', marginBottom: 10 }}>
          Streams RiskLink DLM ELTs and HD-model PLTs straight from SQL Server at native Area/State granularity (skipping CSV exports). Pair with <strong>Settings → Region Mapping</strong> to aggregate states into firm-defined regions.
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))', gap: 10, fontSize: 12 }}>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>RDM SQL Server Host</span>
            <input
              type="text"
              aria-label="RMS RDM SQL Server Host"
              value={rmsRdmHost}
              onChange={(e) => setRmsRdmHost(e.target.value)}
              placeholder="e.g. sql-rms.company.internal,1433"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>RDM Database Name</span>
            <input
              type="text"
              aria-label="RMS RDM Database Name"
              value={rmsRdmDatabase}
              onChange={(e) => setRmsRdmDatabase(e.target.value)}
              placeholder="e.g. RMS_RDM_2027"
            />
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>SQL Auth Mode</span>
            <select
              aria-label="RMS RDM Auth Mode"
              value={rmsRdmAuthMode}
              onChange={(e) => setRmsRdmAuthMode(e.target.value as 'SQL_LOGIN' | 'KERBEROS_AD')}
            >
              <option value="KERBEROS_AD">Windows AD / Kerberos Integrated</option>
              <option value="SQL_LOGIN">Read-Only SQL Service Login</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Default Perspective</span>
            <select
              aria-label="RMS RDM Default Perspective"
              value={rmsRdmDefaultPerspective}
              onChange={(e) => setRmsRdmDefaultPerspective(e.target.value as 'GU' | 'GR' | 'RL' | 'RP' | 'PF' | 'SS')}
            >
              <option value="RL">RL — Reinsurance Layer / Net</option>
              <option value="GU">GU — Ground Up</option>
              <option value="GR">GR — Gross</option>
              <option value="RP">RP — Retained / Post-Cat</option>
              <option value="PF">PF — Post-Facultative</option>
              <option value="SS">SS — Subject</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Default Pull Granularity</span>
            <select
              aria-label="RMS RDM Default Granularity"
              value={rmsRdmDefaultGranularity}
              onChange={(e) => setRmsRdmDefaultGranularity(e.target.value as 'AREA' | 'STATE' | 'CRESTA' | 'PORTFOLIO')}
            >
              <option value="STATE">State / Area Level (Recommended)</option>
              <option value="AREA">RMS Area Code</option>
              <option value="CRESTA">CRESTA Zone</option>
              <option value="PORTFOLIO">Portfolio ALL Only</option>
            </select>
          </label>
          <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>ODBC Driver</span>
            <select
              aria-label="RMS RDM ODBC Driver"
              value={rmsRdmDriver}
              onChange={(e) => setRmsRdmDriver(e.target.value)}
            >
              <option value="ODBC Driver 18 for SQL Server">ODBC Driver 18 for SQL Server</option>
              <option value="ODBC Driver 17 for SQL Server">ODBC Driver 17 for SQL Server</option>
              <option value="ODBC Driver 13 for SQL Server">ODBC Driver 13 for SQL Server</option>
              <option value="SQL Server">SQL Server</option>
              <option value="FreeTDS">FreeTDS</option>
            </select>
          </label>
          {rmsRdmAuthMode === 'SQL_LOGIN' && (
            <>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Read-Only SQL Username</span>
                <input
                  type="text"
                  aria-label="RMS RDM SQL Username"
                  value={rmsRdmUsername}
                  onChange={(e) => setRmsRdmUsername(e.target.value)}
                  placeholder="svc_kraken_rdm_ro"
                />
              </label>
              <label style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
                <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  SQL Password {d?.rmsRdmHasPassword ? '(Saved — leave blank to keep)' : ''}
                </span>
                <input
                  type="password"
                  aria-label="RMS RDM SQL Password"
                  value={rmsRdmPassword}
                  onChange={(e) => setRmsRdmPassword(e.target.value)}
                  placeholder={d?.rmsRdmHasPassword ? '••••••••••••' : 'Enter read-only SQL password'}
                />
              </label>
            </>
          )}
        </div>
        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginTop: 10, fontSize: 12 }}>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <input
              type="checkbox"
              checked={rmsRdmEncrypt}
              onChange={(e) => setRmsRdmEncrypt(e.target.checked)}
            />
            Encrypt SQL Server TLS Connection
          </label>
          <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <input
              type="checkbox"
              checked={rmsRdmTrustServerCert}
              onChange={(e) => setRmsRdmTrustServerCert(e.target.checked)}
            />
            Trust Self-Signed Internal SQL Server Certificate
          </label>
        </div>
        <details style={{ marginTop: 10 }}>
          <summary style={{ cursor: 'pointer', fontSize: 12, fontWeight: 600, color: 'var(--text-muted)' }}>
            Advanced RDM Schema Table &amp; Column Overrides (Optional)
          </summary>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8, marginTop: 8, fontSize: 12 }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>ELT Table (default: rdm_elt)</span>
              <input type="text" value={rmsRdmEltTable} onChange={(e) => setRmsRdmEltTable(e.target.value)} placeholder="rdm_elt" />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>PLT Table (default: rdm_plt)</span>
              <input type="text" value={rmsRdmPltTable} onChange={(e) => setRmsRdmPltTable(e.target.value)} placeholder="rdm_plt" />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Event Rate Table (default: rdm_event)</span>
              <input type="text" value={rmsRdmRateTable} onChange={(e) => setRmsRdmRateTable(e.target.value)} placeholder="rdm_event" />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Area Column (default: AREACODE)</span>
              <input type="text" value={rmsRdmAreaCol} onChange={(e) => setRmsRdmAreaCol(e.target.value)} placeholder="AREACODE" />
            </label>
          </div>
        </details>
        <details style={{ marginTop: 10 }}>
          <summary style={{ cursor: 'pointer', fontSize: 12, fontWeight: 600, color: 'var(--text-muted)' }}>
            Direct Pull Analysis from RMS RDM (Area/State ELT or PLT)
          </summary>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 8, marginTop: 8, fontSize: 12 }}>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>RDM Analysis ID (ANLSID)</span>
              <input
                type="number"
                min={1}
                value={rdmPullAnalysisId}
                onChange={(e) => setRdmPullAnalysisId(e.target.value)}
                placeholder="e.g. 4058"
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Loss Set Name (optional)</span>
              <input
                type="text"
                value={rdmPullName}
                onChange={(e) => setRdmPullName(e.target.value)}
                placeholder="RMS 24.0 US EQ Nationwide"
              />
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>Peril</span>
              <select value={rdmPullPeril} onChange={(e) => setRdmPullPeril(e.target.value as 'EQ' | 'WS' | 'CS' | 'WT' | 'WF')}>
                <option value="EQ">EQ — Earthquake</option>
                <option value="WS">WS — Windstorm / Hurricane</option>
                <option value="CS">CS — Convective Storm</option>
                <option value="WT">WT — Winterstorm</option>
                <option value="WF">WF — Wildfire</option>
              </select>
            </label>
            <label style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>RDM Result Table</span>
              <select value={rdmPullTableKind} onChange={(e) => setRdmPullTableKind(e.target.value as 'ELT' | 'PLT')}>
                <option value="ELT">ELT (Rust Rayon 100k Sim)</option>
                <option value="PLT">PLT / HD Period Loss Table</option>
              </select>
            </label>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginTop: 8 }}>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 12 }}>
              <input
                type="checkbox"
                checked={rdmPullReconcileAll}
                onChange={(e) => setRdmPullReconcileAll(e.target.checked)}
              />
              Reconcile Area Losses to Portfolio ALL Row
            </label>
            <button
              type="button"
              className="btn btn-ghost"
              disabled={rdmPullMut.isPending || !rdmPullAnalysisId}
              onClick={() => rdmPullMut.mutate(true)}
            >
              Preview SQL Plan (Dry Run)
            </button>
            <button
              type="button"
              className="btn"
              disabled={rdmPullMut.isPending || !rdmPullAnalysisId}
              onClick={() => rdmPullMut.mutate(false)}
            >
              {rdmPullMut.isPending ? 'Pulling…' : 'Pull into Loss Catalog'}
            </button>
          </div>
          {rdmPullMut.isError && (
            <div className="error-banner" style={{ marginTop: 8 }}>
              {String((rdmPullMut.error as Error).message)}
            </div>
          )}
          {rdmPullResult && (
            <div className="card" style={{ marginTop: 8, padding: 8, fontSize: 11.5 }}>
              <div>
                <strong>[{String(rdmPullResult.mode || '').toUpperCase()}]</strong>{' '}
                {String(rdmPullResult.message || 'RDM pull completed.')}
              </div>
              {typeof rdmPullResult.sql === 'string' && (
                <pre style={{ margin: '6px 0 0', whiteSpace: 'pre-wrap', fontSize: 11 }}>{rdmPullResult.sql}</pre>
              )}
            </div>
          )}
        </details>
      </div>
    </section>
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
