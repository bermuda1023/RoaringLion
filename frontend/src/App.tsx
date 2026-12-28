import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState } from 'react';
import { API_BASE, api, fetchJson } from './api/client';
import { fetchPreference, persistPreference } from './api/preferences';
import { AskKrakenWidget } from './components/AskKrakenWidget';
import type { SourceDestination } from './ai/sourceLinks';
import { NavIcon } from './components/NavIcon';
import { ProgrammeSearchChooser } from './components/ProgrammeSearchChooser';
import { AuditTrail } from './components/AuditTrail';
import { ActorNameControl } from './audit/ActorNameControl';
import { ProgrammeBreadcrumb, type WorkflowTab } from './components/ProgrammeBreadcrumb';
import { ProgrammeHeader } from './components/ProgrammeHeader';
import { AllocationAndBranches } from './pages/AllocationAndBranches';
import { BurnAndClaims } from './pages/BurnAndClaims';
import { BusinessPlanning } from './pages/BusinessPlanning';
import { CatModelsAndOps, ModelsAndOperations } from './pages/CatModelsAndOps';
import { SettingsPage, type SettingsSection } from './pages/SettingsPage';
import { ContractManager, type DossierTab } from './pages/ContractManager';
import { ExposureEclipseWorkbench } from './pages/ExposureEclipseWorkbench';
import { PortfolioOptimizer, type OptimizerSubTab } from './pages/PortfolioOptimizer';
import { PortfolioReturns, type PortfolioSubTab } from './pages/PortfolioReturns';
import { ProgrammeFiles } from './pages/ProgrammeFiles';
import { SimSetCatalog } from './pages/SimSetCatalog';
import { StructuringStudio } from './pages/StructuringStudio';
import { SubmissionsInbox } from './pages/SubmissionsInbox';
import { UnderwritingNotes } from './pages/UnderwritingNotes';
import { UserManual } from './pages/UserManual';
import type { HealthStatus, ViewOfRisk } from './types/contracts';
import { openProgrammeId } from './utils/browserSelection';
import { fmtOptimizerCompute } from './utils/format';
import { useContentOverflowsY } from './utils/sidebarOverflow';
import {
  buildAppPath,
  isProgrammeScopedTab,
  normalizeSubView,
  parseAppLocation,
  type AppRoute,
  type TabKey,
} from './utils/urlRouting';

const NAV_GROUPS: { label: string; className?: string; items: { key: TabKey; label: string; icon: string }[] }[] = [
  {
    label: 'Intake',
    className: 'nav-group-intake',
    items: [{ key: 'submissions', label: 'Submissions', icon: 'inbox' }],
  },
  {
    label: 'Underwriting',
    items: [
      { key: 'cms', label: 'Programs', icon: 'ledger' },
      { key: 'modelsops', label: 'Cat Modeling', icon: 'cpu' },
      { key: 'notes', label: 'Underwriting Notes', icon: 'notes' },
      { key: 'burn', label: 'Burn & Claims', icon: 'branch' },
      { key: 'dag', label: 'Structuring Studio', icon: 'graph' },
      { key: 'exposure', label: 'Exposure & Map', icon: 'globe' },
      { key: 'files', label: 'Files', icon: 'file' },
    ],
  },
  {
    label: 'Portfolio',
    items: [
      { key: 'portfolio', label: 'Portfolio Returns', icon: 'pie' },
      { key: 'planning', label: 'Business Planning', icon: 'index' },
      { key: 'optimizer', label: 'Optimizer', icon: 'target' },
      { key: 'allocation', label: 'Retro & Scenarios', icon: 'branch' },
    ],
  },
  {
    label: 'Data & Models',
    items: [
      { key: 'simsets', label: 'Simulation Sets', icon: 'database' },
      { key: 'ops', label: 'Models & Operations', icon: 'cpu' },
    ],
  },
  {
    label: 'Governance',
    items: [{ key: 'benchmarks', label: 'Audit & Benchmarks', icon: 'shield' }],
  },
  {
    label: 'Platform',
    items: [
      { key: 'aisettings', label: 'Settings', icon: 'sliders' },
      { key: 'manual', label: 'User Manual', icon: 'book' },
    ],
  },
];

const PAGE_INFO: Record<TabKey, { title: string; subtitle: string }> = {
  cms: { title: 'Programs', subtitle: 'Programme ledger (Treaty, ILW & Retro), dossiers, layers, and renewal history' },
  submissions: { title: 'Submissions', subtitle: 'Review each draft before it is written to a programme.' },
  exposure: { title: 'Exposure & Map', subtitle: 'Maps, TIV analytics, HURDAT2 & parametric wind fields, live recon hunters, and deal/book stress testing' },
  notes: { title: 'Underwriting Notes', subtitle: 'AI underwriting memo and timestamped programme discussion trail' },
  files: { title: 'Files', subtitle: 'Uploaded documents, slips, and watched folder attachments for this programme' },
  burn: { title: 'Burn & Claims', subtitle: 'Historical claims, PCS matching, exposure trending, Pareto/GPD curve fitting, and optional per-layer EL blending' },
  dag: { title: 'Structuring Studio', subtitle: 'Build layer structures and review loss statistics' },
  portfolio: { title: 'Portfolio Returns', subtitle: 'Live EP curves, return-period analytics, timeline comparisons, and capital allocation' },
  planning: { title: 'Business Planning', subtitle: 'Project a point-in-time book snapshot to a target pro-forma date with renewal roll-forwards, market rate changes, line scaling, and layer edits' },
  optimizer: { title: 'Portfolio Optimizer', subtitle: 'Explore efficient frontiers with layer constraints' },
  allocation: { title: 'Retro & Scenarios', subtitle: 'Retrocession, branching, and historical backtests' },
  simsets: { title: 'Simulation Sets', subtitle: 'Event loss tables and synthetic catalogues' },
  modelsops: { title: 'Cat Modeling', subtitle: 'Deal run builder, live AIR & RMS jobs, and saved modeling recipes' },
  ops: { title: 'Models & Operations', subtitle: 'Book-wide job monitor, master catalog, and model revaluation' },
  benchmarks: { title: 'Audit & Benchmarks', subtitle: 'Run history, freshness, and performance' },
  aisettings: {
    title: 'Settings',
    subtitle: 'Directory of underwriters, analysts, and brokers, and AI provider settings',
  },
  manual: {
    title: 'User Manual',
    subtitle: 'Complete reference guide for underwriting, exposure mapping, structuring, optimization, and governance',
  },
};

function forwardLegacyDossierRoute(route: AppRoute): { route: AppRoute; forwarded: boolean } {
  if (route.tab === 'cms' && route.subView === 'notes') {
    return { route: { tab: 'notes', programmeId: route.programmeId, subView: null }, forwarded: true };
  }
  if (route.tab === 'cms' && route.subView === 'burnclaims') {
    return { route: { tab: 'burn', programmeId: route.programmeId, subView: null }, forwarded: true };
  }
  if (route.tab === 'cms' && route.subView === 'intake') {
    return { route: { tab: 'files', programmeId: route.programmeId, subView: null }, forwarded: true };
  }
  return { route, forwarded: false };
}

interface NavState {
  tab: TabKey;
  sessionProgrammeId: string | null;
  dossierId: string | null;
  subView: string | null;
}

function routeFromNavState(nav: NavState): AppRoute {
  if (nav.tab === 'cms') {
    return {
      tab: 'cms',
      programmeId: nav.dossierId,
      subView: nav.dossierId ? normalizeSubView('cms', nav.subView) : null,
    };
  }
  if (isProgrammeScopedTab(nav.tab)) {
    return {
      tab: nav.tab,
      programmeId: nav.sessionProgrammeId,
      subView: normalizeSubView(nav.tab, nav.subView),
    };
  }
  return {
    tab: nav.tab,
    programmeId: null,
    subView: normalizeSubView(nav.tab, nav.subView),
  };
}

export function App() {
  const [initialParsed] = useState(() => {
    const parsed = parseAppLocation(window.location);
    const { route, forwarded } = forwardLegacyDossierRoute(parsed.route);
    return {
      route,
      redirectTo: forwarded ? buildAppPath(route) : parsed.redirectTo,
    };
  });
  const [tab, setTabState] = useState<TabKey>(initialParsed.route.tab);
  const [lastMainTab, setLastMainTab] = useState<TabKey>(() =>
    initialParsed.route.tab === 'exposure' ? 'dag' : initialParsed.route.tab,
  );
  // Session + URL-driven only; never read from or written to browser storage.
  const [sessionProgrammeId, setSessionProgrammeIdState] = useState<string | null>(initialParsed.route.programmeId);
  const [dossierId, setDossierIdState] = useState<string | null>(
    initialParsed.route.tab === 'cms' ? initialParsed.route.programmeId : null,
  );
  const [subView, setSubViewState] = useState<string | null>(initialParsed.route.subView);

  const aiSettingsReturn = useRef<NavState | null>(null);
  const navRef = useRef<NavState & { pushedInCurrentTick: boolean }>({
    tab: initialParsed.route.tab,
    sessionProgrammeId: initialParsed.route.programmeId,
    dossierId: initialParsed.route.tab === 'cms' ? initialParsed.route.programmeId : null,
    subView: initialParsed.route.subView,
    pushedInCurrentTick: false,
  });

  useEffect(() => {
    if (initialParsed.redirectTo) {
      window.history.replaceState(null, '', initialParsed.redirectTo);
    }
  }, [initialParsed]);

  const commitNav = (patch: Partial<NavState>, options?: { replace?: boolean }) => {
    const prev = navRef.current;
    const nextTab = patch.tab !== undefined ? patch.tab : prev.tab;
    if (nextTab !== prev.tab && prev.tab !== 'exposure') {
      setLastMainTab(prev.tab);
    }
    const nextSessionProg =
      patch.sessionProgrammeId !== undefined ? patch.sessionProgrammeId : prev.sessionProgrammeId;
    const nextDossier = patch.dossierId !== undefined ? patch.dossierId : prev.dossierId;
    const rawSub = patch.subView !== undefined ? patch.subView : nextTab === prev.tab ? prev.subView : null;
    const nextSub = normalizeSubView(nextTab, rawSub);

    navRef.current = {
      ...prev,
      tab: nextTab,
      sessionProgrammeId: nextSessionProg,
      dossierId: nextDossier,
      subView: nextSub,
    };

    setTabState(nextTab);
    setSessionProgrammeIdState(nextSessionProg);
    setDossierIdState(nextDossier);
    setSubViewState(nextSub);

    const nextPath = buildAppPath(routeFromNavState(navRef.current));
    const currentUrl = `${window.location.pathname}${window.location.hash}`;
    if (currentUrl !== nextPath) {
      if (options?.replace || navRef.current.pushedInCurrentTick) {
        window.history.replaceState(null, '', nextPath);
      } else {
        window.history.pushState(null, '', nextPath);
        navRef.current.pushedInCurrentTick = true;
        queueMicrotask(() => {
          navRef.current.pushedInCurrentTick = false;
        });
      }
    }
  };

  const openSettingsRef = useRef<(section?: SettingsSection | null) => void>(() => undefined);

  const [settingsSection, setSettingsSection] = useState<SettingsSection | null>(null);

  const openAiSettings = (section?: SettingsSection | null) => {
    const prev = navRef.current;
    if (prev.tab !== 'aisettings') {
      aiSettingsReturn.current = {
        tab: prev.tab,
        sessionProgrammeId: prev.sessionProgrammeId,
        dossierId: prev.dossierId,
        subView: prev.subView,
      };
    }
    setSettingsSection(section ?? null);
    commitNav({ tab: 'aisettings', subView: null });
  };
  openSettingsRef.current = openAiSettings;

  useEffect(() => {
    const open = (event: Event) => {
      const detail = (event as CustomEvent<{ section?: SettingsSection }>).detail;
      openSettingsRef.current(detail?.section ?? null);
    };
    window.addEventListener('kraken-open-settings', open);
    return () => window.removeEventListener('kraken-open-settings', open);
  }, []);

  const closeAiSettings = () => {
    const back = aiSettingsReturn.current;
    if (back && back.tab !== 'aisettings') {
      commitNav({
        tab: back.tab,
        sessionProgrammeId: back.sessionProgrammeId,
        dossierId: back.dossierId,
        subView: back.subView,
      });
      return;
    }
    commitNav({ tab: 'cms', subView: null });
  };

  const setTab = (next: TabKey) => {
    commitNav({
      tab: next,
      dossierId: next === 'cms' ? null : navRef.current.dossierId,
      subView: null,
    });
  };

  const navigateWorkflowTab = (next: WorkflowTab) => {
    commitNav({
      tab: next,
      dossierId: next === 'cms' ? navRef.current.sessionProgrammeId : navRef.current.dossierId,
      subView: null,
    });
  };

  const setSelectedProgId = (id: string) => {
    const nextId = id || null;
    commitNav({ sessionProgrammeId: nextId });
  };

  useEffect(() => {
    const syncFromLocation = () => {
      const parsed = parseAppLocation(window.location);
      const { route, forwarded } = forwardLegacyDossierRoute(parsed.route);
      const redirectTo = forwarded ? buildAppPath(route) : parsed.redirectTo;
      if (redirectTo) {
        window.history.replaceState(null, '', redirectTo);
      }
      const prev = navRef.current;
      if (route.tab !== prev.tab && prev.tab !== 'exposure') {
        setLastMainTab(prev.tab);
      }
      const nextSessionProg =
        route.tab === 'cms' || route.tab === 'submissions'
          ? route.programmeId ?? prev.sessionProgrammeId
          : isProgrammeScopedTab(route.tab)
            ? route.programmeId
            : prev.sessionProgrammeId;
      const nextDossier = route.tab === 'cms' ? route.programmeId : null;

      navRef.current = {
        ...prev,
        tab: route.tab,
        sessionProgrammeId: nextSessionProg,
        dossierId: nextDossier,
        subView: route.subView,
      };
      setTabState(route.tab);
      setSessionProgrammeIdState(nextSessionProg);
      setDossierIdState(nextDossier);
      setSubViewState(route.subView);
    };
    window.addEventListener('popstate', syncFromLocation);
    window.addEventListener('hashchange', syncFromLocation);
    return () => {
      window.removeEventListener('popstate', syncFromLocation);
      window.removeEventListener('hashchange', syncFromLocation);
    };
  }, []);

  const [navCollapsed, setNavCollapsedState] = useState<boolean>(false);
  const [focusNoteId, setFocusNoteId] = useState<string | null>(null);
  useEffect(() => {
    let active = true;
    void fetchPreference<boolean>('nav-collapsed').then((saved) => {
      if (active && typeof saved === 'boolean') {
        setNavCollapsedState(saved);
      }
    });
    return () => {
      active = false;
    };
  }, []);
  const setNavCollapsed = (update: (prev: boolean) => boolean) => {
    setNavCollapsedState((prev) => {
      const next = update(prev);
      void persistPreference('nav-collapsed', next);
      return next;
    });
  };
  const [portfolioView, setPortfolioViewState] = useState<ViewOfRisk>('ADJUSTED');
  const [totalCapital, setTotalCapitalState] = useState<number>(450);
  const [optimizerPlanId, setOptimizerPlanId] = useState<string | null>(null);
  const [comparePlanId, setComparePlanId] = useState<string | null>(null);
  const [comparePresetId, setComparePresetId] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void fetchPreference<{ totalCapital?: number; portfolioView?: ViewOfRisk }>('desk-context').then((saved) => {
      if (!active || !saved) return;
      if (typeof saved.totalCapital === 'number' && Number.isFinite(saved.totalCapital) && saved.totalCapital > 0) {
        setTotalCapitalState(saved.totalCapital);
      }
      if (saved.portfolioView === 'ADJUSTED' || saved.portfolioView === 'UNADJUSTED') {
        setPortfolioViewState(saved.portfolioView);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  const setPortfolioView = (next: ViewOfRisk) => {
    setPortfolioViewState(next);
    void persistPreference('desk-context', { totalCapital, portfolioView: next });
  };
  const setTotalCapital = (next: number) => {
    setTotalCapitalState(next);
    void persistPreference('desk-context', { totalCapital: next, portfolioView });
  };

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
  const pendingUrlProgId = programmesQ.isPending && sessionProgrammeId ? sessionProgrammeId : '';
  const selectedProg = programmesQ.data?.find((p) => p.programmeId === selectedProgId);
  const titleProgId =
    tab === 'cms'
      ? dossierId
      : tab === 'aisettings'
        ? sessionProgrammeId || dossierId || ''
        : isProgrammeScopedTab(tab)
          ? selectedProgId || pendingUrlProgId
          : '';
  const titleProg = titleProgId ? programmesQ.data?.find((p) => p.programmeId === titleProgId) : undefined;

  useEffect(() => {
    const pageTitle = PAGE_INFO[tab].title;
    document.title = titleProg
      ? `${titleProg.cedentName} — ${titleProg.programmeName} · ${pageTitle} | Kraken`
      : `${pageTitle} | Kraken`;
  }, [tab, titleProg]);

  const benchmarksQ = useQuery({ queryKey: ['benchmarks'], queryFn: api.getBenchmarks, enabled: tab === 'benchmarks' });

  const page = PAGE_INFO[tab];
  const navGroup = NAV_GROUPS.find((g) => g.items.some((item) => item.key === tab))?.label ?? 'Platform';
  const apiUp = healthQ.isSuccess;
  const compute = healthQ.data?.optimizerCompute;
  const computeLabel = apiUp ? fmtOptimizerCompute(compute?.cpuCores, compute?.memoryGb) : null;
  const statusLabel = healthQ.isPending ? 'Connecting…' : apiUp ? 'Systems online' : 'Systems offline';

  const WORKFLOW_TABS: WorkflowTab[] = ['cms', 'modelsops', 'notes', 'burn', 'dag', 'exposure', 'files'];
  const isWorkflowTab = WORKFLOW_TABS.includes(tab as WorkflowTab);
  const headerProgramme =
    tab === 'cms'
      ? (dossierId ? programmesQ.data?.find((p) => p.programmeId === dossierId) : undefined) ?? selectedProg ?? null
      : selectedProg ?? null;

  const openAskSource = (destination: SourceDestination, programmeId: string) => {
    setFocusNoteId(destination.noteId ?? null);
    if (destination.tab === 'exposure') {
      commitNav({ tab: 'exposure', sessionProgrammeId: programmeId, subView: null });
      return;
    }
    if (destination.tab === 'modelsops') {
      commitNav({ tab: 'modelsops', sessionProgrammeId: programmeId, subView: null });
      return;
    }
    if (destination.tab === 'burn' || (destination.tab === 'cms' && destination.subView === 'burnclaims')) {
      commitNav({ tab: 'burn', sessionProgrammeId: programmeId, subView: null });
      return;
    }
    if (destination.tab === 'notes' || (destination.tab === 'cms' && destination.subView === 'notes')) {
      commitNav({ tab: 'notes', sessionProgrammeId: programmeId, subView: null });
      return;
    }
    if (destination.tab === 'files' || (destination.tab === 'cms' && destination.subView === 'intake')) {
      commitNav({ tab: 'files', sessionProgrammeId: programmeId, subView: null });
      return;
    }
    commitNav({
      tab: 'cms',
      dossierId: programmeId,
      sessionProgrammeId: programmeId,
      subView: destination.subView && destination.subView !== 'profile' ? destination.subView : null,
    });
  };

  const askProgrammeId = tab === 'submissions' ? sessionProgrammeId || pendingUrlProgId || '' : titleProgId;
  const askProgrammeRecord = askProgrammeId
    ? programmesQ.data?.find((programme) => programme.programmeId === askProgrammeId)
    : undefined;
  const askProgramme = askProgrammeRecord
    ? {
        programmeId: askProgrammeRecord.programmeId,
        cedentName: askProgrammeRecord.cedentName,
        programmeName: askProgrammeRecord.programmeName,
        renewalPeriod: askProgrammeRecord.renewalPeriod,
      }
    : askProgrammeId
      ? { programmeId: askProgrammeId, cedentName: '', programmeName: '', renewalPeriod: '' }
      : null;
  const askWidget = (
    <AskKrakenWidget
      programme={askProgramme}
      pageKey={tab}
      screen={subView ? `${tab}/${subView}` : tab}
      onOpenSource={(destination, programmeId) => openAskSource(destination, programmeId)}
    />
  );

  // Exposure swaps out the Kraken menu entirely: its own rail takes the sidebar slot and
  // the map gets the full viewport. "Back to main menu" returns to the last page.
  if (tab === 'exposure') {
    const exposureSubView: 'deal' | 'portfolio' = subView === 'portfolio' ? 'portfolio' : 'deal';
    return (
      <div className="exposure-frame">
      <ExposureEclipseWorkbench
        embedded
        programmes={programmesQ.data ?? []}
        selectedProgId={selectedProgId || pendingUrlProgId}
        onSelectProgramme={setSelectedProgId}
        subView={exposureSubView}
        onChangeSubView={(next) => commitNav({ subView: next === 'portfolio' ? 'portfolio' : null })}
        onNavigateTab={(next) => navigateWorkflowTab(next)}
        onOpenStructure={(id) => {
          commitNav({ tab: 'dag', sessionProgrammeId: id || null, subView: null });
        }}
        onBackToMenu={() => setTab(lastMainTab)}
      />
      {askWidget}
      </div>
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
          <a
            href="/contracts"
            className="brand-home-link"
            onClick={(e) => {
              if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
              e.preventDefault();
              setTab('cms');
            }}
            aria-label="Kraken — Go to Programs home"
            title="Go to Programs home"
          >
            <div className="brand-mark">K</div>
            <div className="brand-text">
              <div className="brand-name">Kraken</div>
              <div className="brand-sub">Reinsurance platform</div>
            </div>
          </a>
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
            <div className={`nav-group${g.className ? ` ${g.className}` : ''}`} key={g.label} data-testid={g.label === 'Intake' ? 'nav-intake' : undefined}>
              <div className="nav-group-label">{g.label}</div>
              {g.items.map((item) => (
                <button
                  key={item.key}
                  className={`nav-item ${tab === item.key ? 'active' : ''}`}
                  onClick={() => (item.key === 'aisettings' ? openAiSettings() : setTab(item.key))}
                  aria-current={tab === item.key ? 'page' : undefined}
                  title={`${item.label} — ${PAGE_INFO[item.key].subtitle}`}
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
          <ActorNameControl />
          <div className="nav-label sidebar-credit">Built by Anfossi Capital</div>
        </div>
      </aside>

      <div className="app-main">
        <header className="page-header">
          <div className="page-heading">
            {isWorkflowTab ? (
              <>
                <ProgrammeBreadcrumb
                  current={tab as WorkflowTab}
                  onNavigate={(next) => navigateWorkflowTab(next)}
                />
                <ProgrammeHeader
                  programme={headerProgramme}
                  pageTitle={page.title}
                  pageSubtitle={page.subtitle}
                />
              </>
            ) : (
              <>
                <nav className="crumb" aria-label="Breadcrumb">
                  <span>{navGroup}</span>
                  <span className="crumb-sep" aria-hidden="true">/</span>
                  <span aria-current="page">{page.title}</span>
                </nav>
                <h1 className="page-title">{page.title}</h1>
                <p className="page-subtitle">{page.subtitle}</p>
              </>
            )}
          </div>
          <div className="page-meta">
            <span className="meta-chip">
              Programmes <strong>{programmesQ.data?.length ?? '—'}</strong>
            </span>
          </div>
        </header>

      <main className="main">
        {programmesQ.isError && (
          <div className="error-banner">
            <strong>Backend API unreachable</strong> ({API_BASE || '/api'}):{' '}
            {String((programmesQ.error as Error)?.message ?? 'Network error')}. If this is deployed on Vercel, host the
            FastAPI + Rust backend via the root <code>Dockerfile</code> (e.g. Render/Railway/Fly.io) and set{' '}
            <code>VITE_API_BASE_URL</code> in Vercel Project Settings, then redeploy.
          </div>
        )}
        {tab === 'aisettings' && <SettingsPage onBack={closeAiSettings} initialSection={settingsSection} />}
        {tab === 'manual' && <UserManual />}

        {tab === 'cms' && (
          <ContractManager
            expectedCount={programmesQ.data?.length}
            activeDossierId={dossierId}
            activeDossierTab={((subView as DossierTab | null) ?? 'profile')}
            onDossierRouteChange={(nextDossierId, nextDossierTab) => {
              commitNav({
                tab: 'cms',
                dossierId: nextDossierId,
                sessionProgrammeId: nextDossierId ?? navRef.current.sessionProgrammeId,
                subView: nextDossierId && nextDossierTab !== 'profile' ? nextDossierTab : null,
              });
            }}
            onSelectProgramme={(id) => {
              commitNav({ tab: 'dag', sessionProgrammeId: id || null, subView: null });
            }}
            onOpenExposure={(id) => {
              commitNav({ tab: 'exposure', sessionProgrammeId: id || null, subView: null });
            }}
          />
        )}

        {tab === 'notes' && (
          <UnderwritingNotes
            programme={selectedProg ?? null}
            programmes={programmesQ.data ?? []}
            isLoading={programmesQ.isPending}
            focusNoteId={focusNoteId}
            onSelectProgramme={(id) => commitNav({ tab: 'notes', sessionProgrammeId: id, subView: null })}
            onClearProgramme={() => commitNav({ tab: 'notes', sessionProgrammeId: null, subView: null })}
            onOpenStudio={(id) => commitNav({ tab: 'dag', sessionProgrammeId: id, subView: null })}
          />
        )}

        {tab === 'files' && (
          <ProgrammeFiles
            programme={selectedProg ?? null}
            programmes={programmesQ.data ?? []}
            isLoading={programmesQ.isPending}
            onSelectProgramme={(id) => commitNav({ tab: 'files', sessionProgrammeId: id, subView: null })}
            onClearProgramme={() => commitNav({ tab: 'files', sessionProgrammeId: null, subView: null })}
          />
        )}

        {tab === 'simsets' && <SimSetCatalog />}

        {tab === 'allocation' && <AllocationAndBranches totalCapital={totalCapital} />}

        {tab === 'optimizer' && (
          <PortfolioOptimizer
            totalCapital={totalCapital}
            onChangeCapital={setTotalCapital}
            subTab={((subView as OptimizerSubTab | null) ?? 'config')}
            onChangeSubTab={(next) => commitNav({ subView: next === 'config' ? null : next })}
            initialBusinessPlanId={optimizerPlanId}
          />
        )}

        {tab === 'burn' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {!selectedProg ? (
              <ProgrammeSearchChooser
                programmes={programmesQ.data ?? []}
                onSelect={(id) => commitNav({ tab: 'burn', sessionProgrammeId: id, subView: null })}
              />
            ) : (
              <>
                <div className="page-actions">
                  <button
                    type="button"
                    className="btn btn-ghost"
                    onClick={() => commitNav({ tab: 'burn', sessionProgrammeId: null, subView: null })}
                  >
                    Switch Programme
                  </button>
                  <button
                    type="button"
                    className="btn"
                    onClick={() => commitNav({ tab: 'dag', sessionProgrammeId: selectedProg.programmeId, subView: null })}
                  >
                    Open in Structuring Studio
                  </button>
                </div>
                <BurnAndClaims programme={selectedProg} />
              </>
            )}
          </div>
        )}

        {tab === 'planning' && (
          <BusinessPlanning
            totalCapital={totalCapital}
            portfolioView={portfolioView}
            activePlanId={subView}
            onChangeActivePlanId={(planId) => commitNav({ tab: 'planning', subView: planId })}
            onOpenInOptimizer={(planId) => {
              setOptimizerPlanId(planId);
              commitNav({ tab: 'optimizer', subView: null });
            }}
            onOpenInCompare={(planId) => {
              setComparePlanId(planId);
              commitNav({ tab: 'portfolio', subView: 'variance' });
            }}
          />
        )}

        {tab === 'modelsops' && (
          <CatModelsAndOps
            mode="deal"
            programmes={programmesQ.data ?? []}
            selectedProgId={selectedProgId || pendingUrlProgId}
            onSelectProgramme={setSelectedProgId}
            subView={subView === 'method' ? 'method' : 'workbench'}
            onSubViewChange={(next) => {
              commitNav({ tab: 'modelsops', subView: next === 'method' ? 'method' : null });
            }}
            onOpenStructure={(id) => {
              commitNav({ tab: 'dag', sessionProgrammeId: id || null, subView: null });
            }}
            onOpenExposure={(id) => {
              commitNav({ tab: 'exposure', sessionProgrammeId: id || null, subView: null });
            }}
          />
        )}

        {tab === 'ops' && (
          <ModelsAndOperations
            programmes={programmesQ.data ?? []}
            selectedProgId={selectedProgId || pendingUrlProgId}
            onSelectProgramme={setSelectedProgId}
            onOpenStructure={(id) => {
              commitNav({ tab: 'dag', sessionProgrammeId: id || null, subView: null });
            }}
            onOpenExposure={(id) => {
              commitNav({ tab: 'exposure', sessionProgrammeId: id || null, subView: null });
            }}
            onOpenPortfolioCompare={(branchId) => {
              setComparePresetId(branchId ? `study-${branchId}` : null);
              commitNav({ tab: 'portfolio', subView: 'compare' });
            }}
          />
        )}

        {tab === 'submissions' && (
          <SubmissionsInbox
            programmes={(programmesQ.data ?? []).map((item) => ({
              programmeId: item.programmeId,
              cedentName: item.cedentName,
              programmeName: item.programmeName,
            }))}
            contextProgramme={
              selectedProg
                ? {
                    programmeId: selectedProg.programmeId,
                    cedentName: selectedProg.cedentName,
                    programmeName: selectedProg.programmeName,
                  }
                : null
            }
            onOpenProgramme={(progId) => {
              commitNav({ tab: 'dag', sessionProgrammeId: progId || null, subView: null });
            }}
            onOpenInPrograms={(progId) => {
              commitNav({
                tab: 'cms',
                dossierId: progId,
                sessionProgrammeId: progId,
                subView: null,
              });
            }}
          />
        )}

        {tab === 'dag' && !selectedProg && pendingUrlProgId && (
          <div className="card">
            <p>Loading programme…</p>
          </div>
        )}

        {tab === 'dag' && !selectedProg && !pendingUrlProgId && (
          <ProgrammeSearchChooser
            programmes={programmesQ.data ?? []}
            isLoading={programmesQ.isPending}
            onSelect={setSelectedProgId}
          />
        )}

        {tab === 'dag' && selectedProg && programmesQ.data && (
          <StructuringStudio
            selectedProg={selectedProg}
            allProgrammes={programmesQ.data}
            onSelectProgramme={setSelectedProgId}
            onOpenExposure={(id) => {
              commitNav({ tab: 'exposure', sessionProgrammeId: id || null, subView: null });
            }}
          />
        )}

        {tab === 'portfolio' && (
          <PortfolioReturns
            portfolioView={portfolioView}
            onChangeView={setPortfolioView}
            totalCapital={totalCapital}
            onChangeCapital={setTotalCapital}
            subTab={((subView as PortfolioSubTab | null) ?? 'live')}
            onChangeSubTab={(next) => commitNav({ subView: next === 'live' ? null : next })}
            refreshKey={selectedProg?.upliftSet.version}
            initialComparePlanId={comparePlanId}
            initialComparePresetId={comparePresetId}
          />
        )}

        {tab === 'benchmarks' && (
          <>
            <AuditTrail heading="Audit trail" />
            <div className="card">
              <div className="card-title">
                <span>Performance benchmarks</span>
              </div>
              <pre className="panel mono" style={{ margin: 0, overflowX: 'auto', color: 'var(--accent-soft)' }}>
                {JSON.stringify(benchmarksQ.data ?? {}, null, 2)}
              </pre>
            </div>
          </>
        )}
      </main>
      </div>
      {askWidget}
    </div>
  );
}
