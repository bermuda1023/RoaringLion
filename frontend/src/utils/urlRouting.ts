export type TabKey =
  | 'cms'
  | 'submissions'
  | 'exposure'
  | 'burn'
  | 'notes'
  | 'files'
  | 'simsets'
  | 'dag'
  | 'portfolio'
  | 'planning'
  | 'allocation'
  | 'optimizer'
  | 'modelsops'
  | 'ops'
  | 'benchmarks'
  | 'aisettings'
  | 'manual';

export type DossierSubTab = 'profile' | 'layers' | 'notes' | 'pricing' | 'burnclaims' | 'exposure' | 'intake' | 'history';
export type ExposureSubView = 'deal' | 'portfolio';
export type PortfolioSubView = 'live' | 'compare' | 'variance';
export type OptimizerSubView = 'config' | 'results' | 'portfolio' | 'method';
export type CatModelSubView = 'workbench' | 'method';

export interface AppRoute {
  tab: TabKey;
  programmeId: string | null;
  subView: string | null;
}

export const CANONICAL_TAB_SLUG: Record<TabKey, string> = {
  dag: 'structuring',
  exposure: 'exposuremap',
  burn: 'burn',
  notes: 'notes',
  files: 'files',
  cms: 'contracts',
  modelsops: 'models',
  ops: 'operations',
  submissions: 'submissions',
  portfolio: 'portfolio',
  planning: 'planning',
  optimizer: 'optimizer',
  allocation: 'retro',
  simsets: 'simulations',
  benchmarks: 'audit',
  aisettings: 'settings',
  manual: 'manual',
};

const SLUG_TO_TAB: Record<string, { tab: TabKey; implicitSubView?: string }> = {
  // Structuring Studio
  structuring: { tab: 'dag' },
  'structuring-studio': { tab: 'dag' },
  studio: { tab: 'dag' },
  dag: { tab: 'dag' },

  // Exposure & Map
  exposuremap: { tab: 'exposure' },
  'exposure-map': { tab: 'exposure' },
  exposure: { tab: 'exposure' },
  map: { tab: 'exposure' },
  deterministic: { tab: 'exposure' },

  // Burn & Claims / Experience Rating Workbench
  burn: { tab: 'burn' },
  'burn-claims': { tab: 'burn' },
  experience: { tab: 'burn' },
  pareto: { tab: 'burn' },

  // Programs. /contracts remains the canonical deep link.
  contracts: { tab: 'cms' },
  programs: { tab: 'cms' },
  programmes: { tab: 'cms' },
  cms: { tab: 'cms' },
  dossier: { tab: 'cms' },
  deals: { tab: 'cms' },
  ilw: { tab: 'cms' },
  burnclaims: { tab: 'cms', implicitSubView: 'burnclaims' },

  // Underwriting Notes
  notes: { tab: 'notes' },
  'underwriting-notes': { tab: 'notes' },
  'uw-notes': { tab: 'notes' },

  // Programme Files
  files: { tab: 'files' },
  documents: { tab: 'files' },

  // Cat Modeling (deal-scoped; /models stays the canonical link)
  models: { tab: 'modelsops' },
  modelsops: { tab: 'modelsops' },
  'models-ops': { tab: 'modelsops' },
  catmodels: { tab: 'modelsops' },
  'cat-modeling': { tab: 'modelsops' },

  // Models & Operations (book-scoped)
  operations: { tab: 'ops' },
  ops: { tab: 'ops' },
  'models-operations': { tab: 'ops' },

  // Submissions. /intake remains a legacy alias.
  submissions: { tab: 'submissions' },
  intake: { tab: 'submissions' },

  // Portfolio Returns
  portfolio: { tab: 'portfolio' },
  returns: { tab: 'portfolio' },
  'portfolio-returns': { tab: 'portfolio' },

  // Business Planning
  planning: { tab: 'planning' },
  'business-planning': { tab: 'planning' },
  proforma: { tab: 'planning' },
  plan: { tab: 'planning' },

  // Portfolio Optimizer
  optimizer: { tab: 'optimizer' },
  'portfolio-optimizer': { tab: 'optimizer' },

  // Retro & Scenarios
  retro: { tab: 'allocation' },
  allocation: { tab: 'allocation' },
  scenarios: { tab: 'allocation' },
  'retro-scenarios': { tab: 'allocation' },

  // Simulation Sets
  simulations: { tab: 'simsets' },
  simsets: { tab: 'simsets' },
  'sim-sets': { tab: 'simsets' },

  // Audit & Benchmarks
  audit: { tab: 'benchmarks' },
  benchmarks: { tab: 'benchmarks' },
  lineage: { tab: 'benchmarks' },

  // Settings. /ai-settings remains a legacy alias and redirects to /settings.
  settings: { tab: 'aisettings' },
  'ai-settings': { tab: 'aisettings' },

  // User Manual
  manual: { tab: 'manual' },
  'user-manual': { tab: 'manual' },
  guide: { tab: 'manual' },
  docs: { tab: 'manual' },
  help: { tab: 'manual' },
};

const PROGRAMME_SCOPED_TABS = new Set<TabKey>(['dag', 'exposure', 'burn', 'cms', 'modelsops', 'notes', 'files']);

const DOSSIER_SUB_TABS = new Set<string>(['profile', 'layers', 'notes', 'pricing', 'burnclaims', 'exposure', 'intake', 'history']);
const EXPOSURE_SUB_VIEWS = new Set<string>(['deal', 'portfolio']);
const PORTFOLIO_SUB_VIEWS = new Set<string>(['live', 'compare', 'variance']);
const OPTIMIZER_SUB_VIEWS = new Set<string>(['config', 'results', 'portfolio', 'method']);
const MODELS_SUB_VIEWS = new Set<string>(['workbench', 'method']);

export function isProgrammeScopedTab(tab: TabKey): boolean {
  return PROGRAMME_SCOPED_TABS.has(tab);
}

function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function splitSegments(rawPath: string): string[] {
  return rawPath
    .split('/')
    .map((s) => safeDecode(s.trim()))
    .filter(Boolean);
}

function resolveSlug(raw: string): { tab: TabKey; implicitSubView: string | null } | null {
  const hit = SLUG_TO_TAB[raw.toLowerCase()];
  if (!hit) return null;
  return { tab: hit.tab, implicitSubView: hit.implicitSubView ?? null };
}

export function normalizeSubView(tab: TabKey, raw: string | null | undefined): string | null {
  if (!raw) return null;
  const lower = raw.toLowerCase();
  switch (tab) {
    case 'cms':
      if (!DOSSIER_SUB_TABS.has(lower) || lower === 'profile') return null;
      return lower;
    case 'exposure':
      if (!EXPOSURE_SUB_VIEWS.has(lower) || lower === 'deal') return null;
      return lower;
    case 'portfolio':
      if (!PORTFOLIO_SUB_VIEWS.has(lower) || lower === 'live') return null;
      return lower;
    case 'optimizer':
      if (!OPTIMIZER_SUB_VIEWS.has(lower) || lower === 'config') return null;
      return lower;
    case 'modelsops':
      if (!MODELS_SUB_VIEWS.has(lower) || lower === 'workbench') return null;
      return lower;
    case 'planning': {
      const trimmed = raw.trim();
      return trimmed ? trimmed : null;
    }
    default:
      return null;
  }
}

function isKnownSubView(tab: TabKey, raw: string): boolean {
  const lower = raw.toLowerCase();
  switch (tab) {
    case 'cms':
      return DOSSIER_SUB_TABS.has(lower);
    case 'exposure':
      return EXPOSURE_SUB_VIEWS.has(lower);
    case 'portfolio':
      return PORTFOLIO_SUB_VIEWS.has(lower);
    case 'optimizer':
      return OPTIMIZER_SUB_VIEWS.has(lower);
    case 'modelsops':
      return MODELS_SUB_VIEWS.has(lower);
    case 'planning':
      return Boolean(raw.trim());
    default:
      return false;
  }
}

function parseSegments(segments: string[]): { route: AppRoute; canonical: boolean } {
  if (segments.length === 0) {
    return {
      route: { tab: 'dag', programmeId: null, subView: null },
      canonical: true,
    };
  }

  const [seg0, seg1, seg2] = segments;
  const firstPage = resolveSlug(seg0);

  if (firstPage) {
    const { tab, implicitSubView } = firstPage;
    const isCanonicalSlug = seg0 === CANONICAL_TAB_SLUG[tab] && !implicitSubView;

    if (segments.length === 1) {
      // e.g. /structuring, /exposuremap, /contracts, /optimizer, or legacy /burnclaims
      const subView = tab === 'cms' ? null : normalizeSubView(tab, implicitSubView);
      return {
        route: { tab, programmeId: null, subView },
        canonical: isCanonicalSlug,
      };
    }

    if (segments.length === 2) {
      if (tab === 'submissions') {
        return {
          route: { tab: 'submissions', programmeId: seg1, subView: null },
          canonical: false,
        };
      }
      if (isKnownSubView(tab, seg1)) {
        const subView = normalizeSubView(tab, seg1);
        const canonical =
          isCanonicalSlug &&
          tab !== 'cms' &&
          subView !== null &&
          seg1 === subView;
        return {
          route: { tab, programmeId: null, subView },
          canonical,
        };
      }
      if (isProgrammeScopedTab(tab)) {
        // Reversed order like /structuring/prog-farmers-us-27 -> normalize to /prog-farmers-us-27/structuring
        return {
          route: { tab, programmeId: seg1, subView: normalizeSubView(tab, implicitSubView) },
          canonical: false,
        };
      }
      return {
        route: { tab, programmeId: null, subView: null },
        canonical: false,
      };
    }

    // 3+ segments starting with a page slug, e.g. /contracts/prog-farmers-us-27/pricing
    if (tab === 'submissions') {
      return {
        route: { tab: 'submissions', programmeId: seg1, subView: null },
        canonical: false,
      };
    }
    if (isProgrammeScopedTab(tab)) {
      return {
        route: { tab, programmeId: seg1, subView: normalizeSubView(tab, seg2) },
        canonical: false,
      };
    }
    return {
      route: { tab, programmeId: null, subView: normalizeSubView(tab, seg1) },
      canonical: false,
    };
  }

  // seg0 is not a page slug -> treat seg0 as <programmeId>
  if (segments.length === 1) {
    // Bare /<programmeId> -> open in Structuring Studio and normalize to /<programmeId>/structuring
    return {
      route: { tab: 'dag', programmeId: seg0, subView: null },
      canonical: false,
    };
  }

  const secondPage = resolveSlug(seg1);
  if (secondPage) {
    const { tab, implicitSubView } = secondPage;
    if (tab === 'submissions') {
      const canonical = seg1 === CANONICAL_TAB_SLUG.submissions && !implicitSubView && segments.length === 2;
      return {
        route: { tab: 'submissions', programmeId: seg0, subView: null },
        canonical,
      };
    }
    if (!isProgrammeScopedTab(tab)) {
      return {
        route: { tab, programmeId: null, subView: normalizeSubView(tab, seg2) },
        canonical: false,
      };
    }
    const rawSub = segments.length >= 3 ? seg2 : implicitSubView;
    const subView = normalizeSubView(tab, rawSub);
    const isCanonicalSlug = seg1 === CANONICAL_TAB_SLUG[tab] && !implicitSubView;
    const isCanonicalSub =
      segments.length === 2
        ? subView === null
        : segments.length === 3 && subView !== null && seg2 === subView;
    return {
      route: { tab, programmeId: seg0, subView },
      canonical: isCanonicalSlug && isCanonicalSub,
    };
  }

  return {
    route: { tab: 'dag', programmeId: null, subView: null },
    canonical: false,
  };
}

export function buildAppPath(route: AppRoute): string {
  const slug = CANONICAL_TAB_SLUG[route.tab];
  const rawId = route.programmeId?.trim() ?? '';
  // Submissions is not a programme workflow tab, but a legacy /<id>/submissions link keeps that id.
  const progId = rawId && (isProgrammeScopedTab(route.tab) || route.tab === 'submissions') ? rawId : '';
  const subView = normalizeSubView(route.tab, route.subView);
  // A dossier sub-tab only applies when a programme dossier is open.
  const effectiveSub = route.tab === 'cms' && !progId ? null : subView;

  const parts: string[] = [];
  if (progId) parts.push(encodeURIComponent(progId));
  parts.push(slug);
  if (effectiveSub) parts.push(encodeURIComponent(effectiveSub));
  return `/${parts.join('/')}`;
}

export function parseAppLocation(loc: { pathname: string; hash: string }): {
  route: AppRoute;
  redirectTo: string | null;
} {
  const rawHash = (loc.hash ?? '').replace(/^#/, '').trim();
  if (rawHash) {
    const hashSegments = splitSegments(rawHash);
    if (hashSegments.length > 0) {
      const { route } = parseSegments(hashSegments);
      return {
        route,
        redirectTo: buildAppPath(route),
      };
    }
  }

  const pathSegments = splitSegments(loc.pathname ?? '/');
  if (pathSegments.length === 0) {
    return {
      route: { tab: 'dag', programmeId: null, subView: null },
      redirectTo: null,
    };
  }

  const { route, canonical } = parseSegments(pathSegments);
  const expectedPath = buildAppPath(route);
  const needsRedirect = !canonical || loc.pathname !== expectedPath;
  return {
    route,
    redirectTo: needsRedirect ? expectedPath : null,
  };
}
