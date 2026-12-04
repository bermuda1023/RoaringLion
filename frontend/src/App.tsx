import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { API_BASE, api, fetchJson } from './api/client';
import { NavIcon } from './components/NavIcon';
import { SortableTh } from './components/SortableTh';
import { ProgrammeBreadcrumb, type WorkflowTab } from './components/ProgrammeBreadcrumb';
import { AllocationAndBranches } from './pages/AllocationAndBranches';
import { CatModelsAndOps } from './pages/CatModelsAndOps';
import { ContractManager } from './pages/ContractManager';
import { ExposureEclipseWorkbench } from './pages/ExposureEclipseWorkbench';
import { PortfolioOptimizer } from './pages/PortfolioOptimizer';
import { PortfolioReturns } from './pages/PortfolioReturns';
import { SimSetCatalog } from './pages/SimSetCatalog';
import { StructuringStudio } from './pages/StructuringStudio';
import { SubmissionsInbox } from './pages/SubmissionsInbox';
import type { HealthStatus, ViewOfRisk } from './types/contracts';
import { openProgrammeId } from './utils/browserSelection';
import { fmtOptimizerCompute } from './utils/format';
import { sortBy, toggleSort, type TableSort } from './utils/tableSort';
import { useContentOverflowsY } from './utils/sidebarOverflow';

type TabKey =
  | 'cms'
  | 'submissions'
  | 'exposure'
  | 'simsets'
  | 'dag'
  | 'portfolio'
  | 'allocation'
  | 'optimizer'
  | 'modelsops'
  | 'benchmarks';

const NAV_GROUPS: { label: string; items: { key: TabKey; label: string; icon: string }[] }[] = [
  {
    label: 'Underwriting',
    items: [
      { key: 'cms', label: 'Contracts', icon: 'ledger' },
      { key: 'submissions', label: 'Submissions', icon: 'inbox' },
      { key: 'exposure', label: 'Exposure & Map', icon: 'globe' },
      { key: 'dag', label: 'Structuring Studio', icon: 'graph' },
    ],
  },
  {
    label: 'Portfolio',
    items: [
      { key: 'portfolio', label: 'Portfolio Returns', icon: 'pie' },
      { key: 'optimizer', label: 'Optimizer', icon: 'target' },
      { key: 'allocation', label: 'Retro & Scenarios', icon: 'branch' },
    ],
  },
  {
    label: 'Data & Models',
    items: [
      { key: 'simsets', label: 'Simulation Sets', icon: 'database' },
      { key: 'modelsops', label: 'Models & Operations', icon: 'cpu' },
    ],
  },
  {
    label: 'Governance',
    items: [{ key: 'benchmarks', label: 'Audit & Benchmarks', icon: 'shield' }],
  },
];

const PAGE_INFO: Record<TabKey, { title: string; subtitle: string }> = {
  cms: { title: 'Contract Management', subtitle: 'Programme ledger (Treaty, ILW & Retro), dossiers, burn & claims, and renewal history' },
  submissions: { title: 'Submission Intake', subtitle: 'Drop-in, Email, and Watched Folder intake — draft review before writing to CMS' },
  exposure: { title: 'Exposure & Impact', subtitle: 'Maps, TIV analytics, HURDAT2 & parametric wind fields, live recon hunters, and deal/book stress testing' },
  dag: { title: 'Structuring Studio', subtitle: 'Build layer structures and review loss statistics' },
  portfolio: { title: 'Portfolio Returns', subtitle: 'Live EP curves, return-period analytics, timeline comparisons, and capital allocation' },
  optimizer: { title: 'Portfolio Optimizer', subtitle: 'Explore efficient frontiers with layer constraints' },
  allocation: { title: 'Retro & Scenarios', subtitle: 'Retrocession, branching, and historical backtests' },
  simsets: { title: 'Simulation Sets', subtitle: 'Event loss tables and synthetic catalogues' },
  modelsops: { title: 'Models & Operations', subtitle: 'Model jobs, exposure sync, and fund ops' },
  benchmarks: { title: 'Audit & Benchmarks', subtitle: 'Run history, freshness, and performance' },
};

function resolveHashTab(rawHash: string): { tab: TabKey; redirected: boolean } {
  const raw = rawHash.replace(/^#/, '');
  if (raw === 'ilw' || raw === 'burnclaims') return { tab: 'cms', redirected: true };
  if (raw === 'deterministic') return { tab: 'exposure', redirected: true };
  if (raw in PAGE_INFO) return { tab: raw as TabKey, redirected: false };
  return { tab: 'dag', redirected: false };
}

export function App() {
  const [tab, setTabState] = useState<TabKey>(() => {
    const { tab: resolved, redirected } = resolveHashTab(window.location.hash);
    if (redirected) {
      window.history.replaceState(null, '', `#${resolved}`);
    }
    return resolved;
  });
  const [lastMainTab, setLastMainTab] = useState<TabKey>(() => (tab === 'exposure' ? 'dag' : tab));
  const [manifestSort, setManifestSort] = useState<TableSort | null>(null);
  const onManifestSort = (column: string) => setManifestSort((current) => toggleSort(current, column));
  const setTab = (next: TabKey) => {
    if (tab !== 'exposure') setLastMainTab(tab);
    setTabState(next);
    window.history.replaceState(null, '', `#${next}`);
  };

  useEffect(() => {
    const onHashChange = () => {
      const { tab: resolved, redirected } = resolveHashTab(window.location.hash);
      setTabState(resolved);
      if (redirected) {
        window.history.replaceState(null, '', `#${resolved}`);
      }
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  const [navCollapsed, setNavCollapsedState] = useState<boolean>(
    () => typeof window !== 'undefined' && window.localStorage?.getItem('kraken-nav-collapsed') === '1',
  );
  const setNavCollapsed = (update: (prev: boolean) => boolean) => {
    setNavCollapsedState((prev) => {
      const next = update(prev);
      window.localStorage?.setItem('kraken-nav-collapsed', next ? '1' : '0');
      return next;
    });
  };
  // Session-only. A reload starts with nothing selected and does not restore a browser-saved account.
  const [sessionProgrammeId, setSessionProgrammeId] = useState<string | null>(null);
  const [portfolioView, setPortfolioView] = useState<ViewOfRisk>('ADJUSTED');
  const [totalCapital, setTotalCapital] = useState<number>(450);

  const qc = useQueryClient();
  const programmesQ = useQuery({ queryKey: ['programmes'], queryFn: api.listProgrammes });
  const healthQ = useQuery({
    queryKey: ['health'],
    queryFn: () => fetchJson<HealthStatus>('/api/health'),
    refetchInterval: 30_000,
    retry: 1,
  });
  const [sidebarEl, setSidebarEl] = useState<HTMLElement | null>(null);
  const sidebarOverflows = useContentOverflowsY(sidebarEl);

  // Keep header Programmes pill and CMS Contracts ledger in sync across backend deploys/restarts.
  useEffect(() => {
    const serverCount = healthQ.data?.programmesLoaded;
    if (typeof serverCount !== 'number') return;
    if (programmesQ.data && programmesQ.data.length !== serverCount && !programmesQ.isFetching) {
      qc.invalidateQueries({ queryKey: ['programmes'] });
    }
    const cachedContracts = qc.getQueryData<unknown[]>(['contracts']);
    if (Array.isArray(cachedContracts) && cachedContracts.length !== serverCount) {
      qc.invalidateQueries({ queryKey: ['contracts'] });
    }
  }, [healthQ.data?.programmesLoaded, programmesQ.data?.length, programmesQ.isFetching, qc]);

  useEffect(() => {
    const progCount = programmesQ.data?.length;
    if (typeof progCount !== 'number') return;
    const cachedContracts = qc.getQueryData<unknown[]>(['contracts']);
    if (Array.isArray(cachedContracts) && cachedContracts.length !== progCount) {
      qc.invalidateQueries({ queryKey: ['contracts'] });
    }
  }, [programmesQ.data?.length, qc]);
  const selectedProgId = openProgrammeId(programmesQ.data, sessionProgrammeId);
  const setSelectedProgId = (id: string) => setSessionProgrammeId(id || null);
  const selectedProg = programmesQ.data?.find((p) => p.programmeId === selectedProgId);

  const benchmarksQ = useQuery({ queryKey: ['benchmarks'], queryFn: api.getBenchmarks, enabled: tab === 'benchmarks' });
  const manifestsQ = useQuery({ queryKey: ['manifests', tab], queryFn: api.listManifests, enabled: tab === 'benchmarks' });
  const stalenessQ = useQuery({ queryKey: ['staleness', tab], queryFn: api.checkStaleness, enabled: tab === 'benchmarks' });

  const staleMap = Object.fromEntries((stalenessQ.data ?? []).map((s) => [s.manifestId, s]));

  const page = PAGE_INFO[tab];
  const navGroup = NAV_GROUPS.find((g) => g.items.some((item) => item.key === tab))?.label ?? 'Desk';
  const apiUp = healthQ.isSuccess;
  const compute = healthQ.data?.optimizerCompute;
  const computeLabel = apiUp ? fmtOptimizerCompute(compute?.cpuCores, compute?.memoryGb) : null;
  const statusLabel = healthQ.isPending ? 'Connecting…' : apiUp ? 'Systems online' : 'Systems offline';

  const WORKFLOW_TABS: WorkflowTab[] = ['submissions', 'cms', 'modelsops', 'dag', 'exposure'];
  const isWorkflowTab = WORKFLOW_TABS.includes(tab as WorkflowTab);

  // Exposure swaps out the Kraken menu entirely: its own rail takes the sidebar slot and
  // the map gets the full viewport. "Back to main menu" returns to the last page.
  if (tab === 'exposure') {
    return (
      <ExposureEclipseWorkbench
        embedded
        programmes={programmesQ.data ?? []}
        selectedProgId={selectedProgId}
        onSelectProgramme={setSelectedProgId}
        onNavigateTab={(next) => setTab(next)}
        onOpenStructure={(id) => {
          setSelectedProgId(id);
          setTab('dag');
        }}
        onBackToMenu={() => setTab(lastMainTab)}
      />
    );
  }

  return (
    <div className={`app-shell ${navCollapsed ? 'nav-collapsed' : ''}`}>
      <aside
        ref={setSidebarEl}
        className="sidebar"
        data-testid="kraken-sidebar"
        data-overflow={sidebarOverflows ? 'true' : 'false'}
        style={{ scrollbarWidth: sidebarOverflows ? 'thin' : 'none' }}
      >
        <div className="brand">
          <div className="brand-mark">K</div>
          <div className="brand-text">
            <div className="brand-name">Kraken</div>
            <div className="brand-sub">Catastrophe reinsurance desk</div>
          </div>
          <button
            type="button"
            className="nav-collapse-btn"
            onClick={() => setNavCollapsed((v) => !v)}
            aria-label={navCollapsed ? 'Show menu' : 'Hide menu'}
            title={navCollapsed ? 'Show menu' : 'Hide menu'}
            data-testid="kraken-nav-toggle"
          >
            {navCollapsed ? '▶' : '◀'}
          </button>
        </div>
        <nav aria-label="Primary navigation" style={{ display: 'contents' }}>
          {NAV_GROUPS.map((g) => (
            <div className="nav-group" key={g.label}>
              <div className="nav-group-label">{g.label}</div>
              {g.items.map((item) => (
                <button
                  key={item.key}
                  className={`nav-item ${tab === item.key ? 'active' : ''}`}
                  onClick={() => setTab(item.key)}
                  aria-current={tab === item.key ? 'page' : undefined}
                  title={navCollapsed ? item.label : undefined}
                >
                  <NavIcon name={item.icon} />
                  <span className="nav-label">{item.label}</span>
                </button>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-footer">
          <div data-testid="sidebar-status">
            <span className={`status-dot ${healthQ.isPending ? 'pending' : apiUp ? 'ok' : 'down'}`} />
            <span className="nav-label">{statusLabel}</span>
            {computeLabel && (
              <span className="nav-label sidebar-compute" data-testid="optimizer-compute">
                {computeLabel}
              </span>
            )}
          </div>
          <div className="nav-label">Simulation &amp; portfolio engine</div>
          <div className="nav-label sidebar-credit">Built by Anfossi Capital</div>
        </div>
      </aside>

      <div className="app-main">
        <header className="page-header">
          <div className="page-heading">
            <h1 className="page-title">{page.title}</h1>
            <p className="page-subtitle">{page.subtitle}</p>
            <nav className="crumb" aria-label="Breadcrumb">
              <span>{navGroup}</span>
              <span className="crumb-sep" aria-hidden="true">/</span>
              <span aria-current="page">{page.title}</span>
            </nav>
          </div>
          <div className="page-meta">
            {selectedProg && ['dag', 'exposure'].includes(tab) && (
              <span className="meta-chip">
                Programme <strong>{selectedProg.cedentName}</strong>
              </span>
            )}
            <span className="meta-chip">
              Programmes <strong>{programmesQ.data?.length ?? '—'}</strong>
            </span>
          </div>
        </header>

      <main className="main">
        {isWorkflowTab && (
          <ProgrammeBreadcrumb
            current={tab as WorkflowTab}
            programmeId={selectedProg?.programmeId ?? selectedProgId}
            cedentName={selectedProg?.cedentName}
            programmeName={selectedProg?.programmeName}
            status={selectedProg?.status}
            onNavigate={(next) => setTab(next)}
          />
        )}
        {programmesQ.isError && (
          <div className="error-banner">
            <strong>Backend API unreachable</strong> ({API_BASE || '/api'}):{' '}
            {String((programmesQ.error as Error)?.message ?? 'Network error')}. If this is deployed on Vercel, host the
            FastAPI + Rust backend via the root <code>Dockerfile</code> (e.g. Render/Railway/Fly.io) and set{' '}
            <code>VITE_API_BASE_URL</code> in Vercel Project Settings, then redeploy.
          </div>
        )}
        {tab === 'cms' && (
          <ContractManager
            expectedCount={programmesQ.data?.length}
            onSelectProgramme={(id) => {
              setSelectedProgId(id);
              setTab('dag');
            }}
            onOpenExposure={(id) => {
              setSelectedProgId(id);
              setTab('exposure');
            }}
          />
        )}

        {tab === 'simsets' && <SimSetCatalog />}

        {tab === 'allocation' && <AllocationAndBranches totalCapital={totalCapital} />}

        {tab === 'optimizer' && (
          <PortfolioOptimizer totalCapital={totalCapital} onChangeCapital={setTotalCapital} />
        )}

        {tab === 'modelsops' && (
          <CatModelsAndOps
            programmes={programmesQ.data ?? []}
            selectedProgId={selectedProgId}
            onSelectProgramme={setSelectedProgId}
            onOpenStructure={(id) => {
              setSelectedProgId(id);
              setTab('dag');
            }}
            onOpenExposure={(id) => {
              setSelectedProgId(id);
              setTab('exposure');
            }}
          />
        )}

        {tab === 'submissions' && (
          <SubmissionsInbox
            onOpenProgramme={(progId) => {
              setSelectedProgId(progId);
              setTab('dag');
            }}
          />
        )}

        {tab === 'dag' && !selectedProg && (
          <div className="card" data-testid="programme-chooser">
            <div className="card-title">
              <span>Choose a programme</span>
            </div>
            {programmesQ.isPending && <p>Loading programmes…</p>}
            {programmesQ.data?.length === 0 && <p>No programmes yet.</p>}
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: 8 }}>
              {programmesQ.data?.map((p) => (
                <button
                  key={p.programmeId}
                  type="button"
                  className="btn btn-ghost"
                  onClick={() => setSelectedProgId(p.programmeId)}
                >
                  {p.cedentName} — {p.programmeName}
                </button>
              ))}
            </div>
          </div>
        )}

        {tab === 'dag' && selectedProg && programmesQ.data && (
          <StructuringStudio
            selectedProg={selectedProg}
            onSelectProgramme={setSelectedProgId}
            onOpenExposure={(id) => {
              setSelectedProgId(id);
              setTab('exposure');
            }}
          />
        )}

        {tab === 'portfolio' && (
          <PortfolioReturns
            portfolioView={portfolioView}
            onChangeView={setPortfolioView}
            totalCapital={totalCapital}
            onChangeCapital={setTotalCapital}
            refreshKey={selectedProg?.upliftSet.version}
          />
        )}

        {tab === 'benchmarks' && (
          <>
            <div className="card">
              <div className="card-title">
                <span>Performance benchmarks</span>
              </div>
              <pre className="panel mono" style={{ margin: 0, overflowX: 'auto', color: 'var(--accent-soft)' }}>
                {JSON.stringify(benchmarksQ.data ?? {}, null, 2)}
              </pre>
            </div>
            <div className="card">
              <div className="card-title">
                <span>Run history & freshness ({manifestsQ.data?.length ?? 0})</span>
              </div>
              <div className="table-wrap"><table>
                <thead>
                  <tr>
                    <SortableTh column="id" sort={manifestSort} onSort={onManifestSort}>Manifest ID</SortableTh>
                    <SortableTh column="run" sort={manifestSort} onSort={onManifestSort}>Run Type</SortableTh>
                    <SortableTh column="fresh" sort={manifestSort} onSort={onManifestSort}>Freshness</SortableTh>
                    <SortableTh column="hash" sort={manifestSort} onSort={onManifestSort}>Output Hash</SortableTh>
                    <SortableTh column="chain" sort={manifestSort} onSort={onManifestSort}>Breadcrumb Chain</SortableTh>
                  </tr>
                </thead>
                <tbody>
                  {sortBy(manifestsQ.data ?? [], manifestSort, (m, column) => {
                    const st = staleMap[m.manifestId];
                    switch (column) {
                      case 'id':
                        return m.manifestId;
                      case 'run':
                        return m.runType;
                      case 'fresh':
                        return st?.isStale ? 'Stale' : 'Fresh';
                      case 'hash':
                        return `#${m.outputHash}`;
                      case 'chain':
                        return m.breadcrumb.map((b) => `${b.entityType}:${b.entityId}`).join(' › ');
                      default:
                        return null;
                    }
                  }).map((m) => {
                    const st = staleMap[m.manifestId];
                    return (
                      <tr key={m.manifestId}>
                        <td style={{ fontFamily: 'var(--mono)', color: 'var(--teal)' }}>{m.manifestId}</td>
                        <td>{m.runType}</td>
                        <td>
                          {st?.isStale ? (
                            <span className="fail" title={st.staleReasons.join('; ')}>
                              Stale
                            </span>
                          ) : (
                            <span className="pass">Fresh</span>
                          )}
                        </td>
                        <td style={{ fontFamily: 'var(--mono)' }}>#{m.outputHash}</td>
                        <td className="wrap" style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                          {m.breadcrumb.map((b) => `${b.entityType}:${b.entityId}`).join(' › ')}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table></div>
            </div>
          </>
        )}
      </main>
      </div>
    </div>
  );
}
