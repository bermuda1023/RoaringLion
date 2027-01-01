import type {
  DagEvalResponse,
  DeterministicLossRow,
  DeterministicRunResponse,
  GraphTemplate,
  PortfolioCompareOptionsResponse,
  PortfolioCompareRequest,
  PortfolioCompareResponse,
  PortfolioHedgeComparisonResponse,
  PortfolioRollupResponse,
  PortfolioSnapshotInfo,
  ProgrammeDeal,
  RunManifest,
  UpliftRule,
  ViewOfRisk,
} from '../types/contracts';
import type { DealAnalyticsResponse } from '../types/dealAnalytics';
import type { ModelYoyEpRequest, ModelYoyEpResponse } from '../types/modelYoyEp';
import type { BusinessPlanSummary } from '../types/businessPlanning';
import { actorNameHeaders } from '../audit/rememberedName';

export interface AuditEvent {
  eventId: string;
  group: 'business' | 'routine';
  eventType: string;
  programmeId?: string | null;
  programmeName?: string | null;
  layerId?: string | null;
  layerLabel?: string | null;
  createdAt: string;
  actorName?: string | null;
  actorAddress?: string | null;
  systemJob?: string | null;
  actorLabel: string;
  nameUnverified: boolean;
  nameNote: string;
  summary: string;
  readNote?: string | null;
  before?: unknown;
  after?: unknown;
  changes?: { label: string; before: string; after: string }[];
  source: string;
}

export interface AuditPage {
  items: AuditEvent[];
  total: number;
  limit: number;
  offset: number;
  group: 'business' | 'routine';
}

export interface AuditQuery {
  group: 'business' | 'routine';
  programmeId?: string | null;
  deal?: string;
  layerId?: string;
  eventType?: string;
  name?: string;
  dateFrom?: string;
  dateTo?: string;
  sort?: string;
  direction?: 'asc' | 'desc';
  limit?: number;
  offset?: number;
}

export interface ProgrammeProfile {
  uniqueCode: string;
  programCode: string;
  legalEntity: string;
  tradingUnit: string;
  planningClass: string;
  newOrRenewal: string;
  workflowStage?: string;
  isMultiYear: boolean;
  writtenDate?: string | null;
  externalFilePath?: string | null;
  cedentGroup: string;
  cedentCountry: string;
  cedentCreditRating: string;
  brokerGroup: string;
  placingBroker?: string | null;
  closingBroker?: string | null;
  brokerContact?: string | null;
  mgaCode?: string | null;
  underwriterAssistant?: string | null;
  pricingAnalyst?: string | null;
  claimHandler?: string | null;
  offeredLine?: number | null;
  contractSignedLineSet?: boolean | null;
  estimatedSignedPct: number;
  limitBasis: string;
  claimTrigger: string;
  lossEventType: string;
  reinstatementBasis: string;
  inuringNote?: string | null;
  economicInflationPct: number;
  socialInflationPct: number;
  gearingEffectPct: number;
  rarcExposurePct: number;
  rarcLayerPct: number;
  rarcPricePct: number;
  rarcTotalPct: number;
  rateChangeBasis?: string;
  rateChangeCustomPct?: number | null;
  rateChangeNote?: string;
  rateChangeEnteredName?: string;
  rateChangeModelVendor?: 'PRIMARY' | 'RMS' | 'AIR' | string;
  priorYearLimitM?: number | null;
  priorYearPremiumM?: number | null;
  priorYearRolPct?: number | null;
  priorYearSignedLine?: number | null;
}

export interface ContractFull extends ProgrammeDeal {
  chainId: string;
  direction: string;
  isHedge: boolean;
  isInwardsRetro?: boolean;
  retroEligible?: boolean | null;
  structure: string;
  instrument: string;
  placement: string;
  inceptionDate?: string | null;
  expiryDate?: string | null;
  portfolioSnapshotDate?: string | null;
  hoursClause: number;
  attachment: number;
  /** Display only: premium-weighted brokerage across the counted layers, worked out on read. */
  brokeragePct: number;
  /** The contract rate as typed. A layer with no rate of its own prices at this rate. */
  contractBrokeragePct?: number | null;
  frontingFeePct: number;
  customTags: string[];
  exposureEclipseProgrammeId?: string | null;
  watchedFolder?: string | null;
  profile: ProgrammeProfile;
  version: number;
  contentHash: string;
}

export interface LossFileRecord {
  fileId: string;
  simSetId: string;
  name: string;
  region: string;
  peril: string;
  regionPeril: string;
  vendor?: string | null;
}

export interface RelatedProgramme {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  treatyYear: number;
  renewalPeriod: string;
  inceptionDate?: string | null;
  expiryDate?: string | null;
  status: string;
  direction?: string;
  isHedge?: boolean;
  structure?: string;
}

export interface PricingBinding {
  contractId: string;
  layerId?: string;
  layerNodeId: string;
  programmeId: string;
}

export interface SimSetDetail {
  simSetId: string;
  name: string;
  sourceFormat: string;
  eventCatalogId: string;
  numTrials: number;
  totalEvents: number;
  currency: string;
  regionPerils: string[];
  lossFiles?: LossFileRecord[];
  contentHash: string;
  parquetPath: string;
  isIndustryCatalog: boolean;
  expectedAnnualLoss?: number | null;
  warnings?: string[];
  manifest?: RunManifest | null;
}

export interface IlwPriceRequest {
  name: string;
  industrySimSetId: string;
  regionPerils: string[];
  triggerType: 'BINARY' | 'PRO_RATA' | 'AGGREGATE' | 'SECOND_EVENT';
  triggerBn: number;
  exhaustionBn?: number | null;
  limitM: number;
  rol: number;
  direction: 'ASSUMED' | 'EXTERNAL_RETRO' | 'INTERNAL_CEDED';
  currency: string;
  portfolioView: ViewOfRisk;
}

export interface IlwPriceResponse {
  name: string;
  industrySimSetId: string;
  eventCatalogId: string;
  regionPerils: string[];
  triggerType: string;
  triggerBn: number;
  exhaustionBn?: number | null;
  limitM: number;
  premiumM: number;
  rol: number;
  direction: string;
  currency: string;
  computeMs: number;
  attachProbPct: number;
  exhaustProbPct: number;
  expectedLossM: number;
  sdM: number;
  elrPct: number;
  indemnityIndexCorrelation: number;
  grossPortfolioTvar250M: number;
  netPortfolioTvar250M: number;
  tvar250ReductionM: number;
  hedgeEffectivenessPct: number;
  basisRiskResidualM: number;
  costPerDollarTvarSaved?: number | null;
  manifest: RunManifest;
}

export interface StaleManifestInfo {
  manifestId: string;
  runType: string;
  isStale: boolean;
  staleReasons: string[];
}

export function normalizeApiBase(raw: string | undefined): string {
  return (raw ?? '').trim().replace(/\/+$/, '');
}

export const API_BASE = normalizeApiBase(import.meta.env.VITE_API_BASE_URL);

export function apiUrl(path: string, base: string = API_BASE): string {
  const trimmedPath = path.trim();
  if (/^https?:\/\//i.test(trimmedPath)) return trimmedPath;
  const cleanBase = normalizeApiBase(base);
  const normalizedPath = trimmedPath.startsWith('/') ? trimmedPath : `/${trimmedPath}`;
  return `${cleanBase}${normalizedPath}`;
}

export function readableError(status: number, text: string): string {
  try {
    const body = JSON.parse(text) as { detail?: unknown };
    if (typeof body.detail === 'string') return body.detail;
    if (Array.isArray(body.detail)) {
      const msgs = body.detail
        .map((d) => (d && typeof d === 'object' && 'msg' in d ? String((d as { msg: unknown }).msg) : ''))
        .filter(Boolean);
      if (msgs.length) return msgs.join('; ');
    }
  } catch {
    // fall through to raw text
  }
  return `HTTP ${status}: ${text.slice(0, 300)}`;
}

function isRetryableNetworkRequest(url: string, init?: RequestInit): boolean {
  const method = (init?.method ?? 'GET').toUpperCase();
  if (method === 'GET' || method === 'HEAD') return true;
  if (method === 'POST') {
    return (
      url.startsWith('/api/optimizer/') ||
      url.startsWith('/api/portfolio/') ||
      url.startsWith('/api/deterministic/')
    );
  }
  return false;
}

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = actorNameHeaders(init?.headers);
  if (init?.body !== undefined && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }
  const reqInit: RequestInit = { ...init, headers };
  const target = apiUrl(url);
  const maxAttempts = isRetryableNetworkRequest(url, init) ? 2 : 1;

  let res: Response | null = null;
  let lastErr: unknown = null;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const t0 = Date.now();
    try {
      res = await fetch(target, reqInit);
      lastErr = null;
      if (attempt < maxAttempts && (res.status === 502 || res.status === 503 || res.status === 504)) {
        const delayMs = Date.now() - t0 >= 45_000 ? 1200 : 600;
        await new Promise((resolve) => setTimeout(resolve, delayMs));
        continue;
      }
      break;
    } catch (err) {
      if (reqInit.signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        throw err;
      }
      lastErr = err;
      if (attempt < maxAttempts) {
        const delayMs = Date.now() - t0 >= 45_000 ? 1200 : 400;
        await new Promise((resolve) => setTimeout(resolve, delayMs));
      }
    }
  }
  if (!res) {
    const detail =
      lastErr instanceof TypeError
        ? `Could not reach backend API (${target}). The server may be restarting or unreachable.`
        : lastErr instanceof Error
          ? lastErr.message
          : String(lastErr ?? 'Network error');
    throw new Error(detail);
  }
  if (!res.ok) {
    throw new Error(readableError(res.status, await res.text()));
  }
  return res.json() as Promise<T>;
}

export function postJson<T>(url: string, body?: unknown): Promise<T> {
  return fetchJson<T>(url, {
    method: 'POST',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

export function putJson<T>(url: string, body?: unknown): Promise<T> {
  return fetchJson<T>(url, {
    method: 'PUT',
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
}

export const api = {
  listProgrammes: () => fetchJson<ProgrammeDeal[]>('/api/programmes'),
  getProgramme: (id: string) => fetchJson<ProgrammeDeal>(`/api/programmes/${id}`),
  listContracts: (params?: { status?: string; search?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.search) qs.set('search', params.search);
    const q = qs.toString();
    return fetchJson<ContractFull[]>(`/api/contracts${q ? `?${q}` : ''}`);
  },
  createContract: (payload: Record<string, unknown>) =>
    fetchJson<ContractFull>('/api/contracts', { method: 'POST', body: JSON.stringify(payload) }),
  updateContract: (id: string, patch: Record<string, unknown>) =>
    fetchJson<ContractFull>(`/api/contracts/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  listSimSets: () => fetchJson<SimSetDetail[]>('/api/sim-sets'),
  listRelatedProgrammes: (programmeId: string) =>
    fetchJson<RelatedProgramme[]>(`/api/programmes/${encodeURIComponent(programmeId)}/related`),
  listPricingBindings: () => fetchJson<PricingBinding[]>('/api/pricing-bindings'),
  ingestYeltFile: async (formData: FormData): Promise<SimSetDetail> => {
    const res = await fetch(apiUrl('/api/sim-sets/ingest/yelt'), { method: 'POST', headers: actorNameHeaders(), body: formData });
    if (!res.ok) throw new Error(readableError(res.status, await res.text()));
    return res.json() as Promise<SimSetDetail>;
  },
  ingestLossFile: async (formData: FormData): Promise<SimSetDetail> => {
    const res = await fetch(apiUrl('/api/sim-sets/ingest/file'), { method: 'POST', headers: actorNameHeaders(), body: formData });
    if (!res.ok) throw new Error(readableError(res.status, await res.text()));
    return res.json() as Promise<SimSetDetail>;
  },
  uploadEventRateTable: async (formData: FormData): Promise<{ catalogId: string; eventCount: number }> => {
    const res = await fetch(apiUrl('/api/sim-sets/event-rates'), { method: 'POST', headers: actorNameHeaders(), body: formData });
    if (!res.ok) throw new Error(readableError(res.status, await res.text()));
    return res.json() as Promise<{ catalogId: string; eventCount: number }>;
  },
  ingestElt: (payload: Record<string, unknown>) =>
    fetchJson<SimSetDetail>('/api/sim-sets/ingest/elt', { method: 'POST', body: JSON.stringify(payload) }),
  priceIlw: (payload: IlwPriceRequest) =>
    fetchJson<IlwPriceResponse>('/api/ilw/price', { method: 'POST', body: JSON.stringify(payload) }),
  promoteIlw: (payload: IlwPriceRequest) =>
    fetchJson<ContractFull>('/api/ilw/promote', { method: 'POST', body: JSON.stringify(payload) }),
  evaluateProgramme: (id: string, simSetId?: string, vendor?: string, draftGraph?: unknown) => {
    const qs = new URLSearchParams();
    if (simSetId) qs.set('simSetId', simSetId);
    if (vendor) qs.set('vendor', vendor);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return fetchJson<DagEvalResponse>(
      `/api/programmes/${id}/evaluate${suffix}`,
      draftGraph !== undefined
        ? { method: 'POST', body: JSON.stringify({ graph: draftGraph }) }
        : { method: 'POST' },
    );
  },
  getDealAnalytics: (id: string) =>
    fetchJson<DealAnalyticsResponse>(`/api/programmes/${encodeURIComponent(id)}/deal-analytics`),
  getModelYoyEp: (id: string, body?: ModelYoyEpRequest) =>
    fetchJson<ModelYoyEpResponse>(`/api/programmes/${encodeURIComponent(id)}/model-yoy-ep`, {
      method: 'POST',
      body: JSON.stringify(body ?? {}),
    }),
  updateGraph: (id: string, graph: unknown, expectedVersion?: number) =>
    fetchJson<ProgrammeDeal>(
      `/api/programmes/${id}/graph${expectedVersion == null ? '' : `?expectedVersion=${expectedVersion}`}`,
      {
        method: 'PUT',
        body: JSON.stringify(graph),
      },
    ),
  bindPreview: (id: string) =>
    fetchJson<
      {
        nodeId: string;
        layerCode: string;
        label: string;
        status: string;
        canBind: boolean;
        reason: string | null;
        pricingNodeId: string | null;
        noLossData?: boolean;
        noLossDataWarning?: string | null;
      }[]
    >(`/api/programmes/${id}/bind-preview`),
  bindProgramme: (
    id: string,
    payload: { layerIds: string[]; actorName?: string; expectedVersion?: number },
  ) =>
    fetchJson<{ contract: ContractFull; bindManifestId: string }>(`/api/programmes/${id}/bind`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listGraphTemplates: (programmeId?: string) =>
    fetchJson<GraphTemplate[]>(`/api/graph-templates${programmeId ? `?programmeId=${encodeURIComponent(programmeId)}` : ''}`),
  updateUplifts: (id: string, rules: UpliftRule[], expectedVersion?: number) =>
    fetchJson<ProgrammeDeal>(
      `/api/programmes/${id}/uplifts${expectedVersion == null ? '' : `?expectedVersion=${expectedVersion}`}`,
      {
        method: 'PUT',
        body: JSON.stringify(rules),
      },
    ),
  getPortfolioRollup: (view: ViewOfRisk, totalCapital: number, includeHedges = true) =>
    fetchJson<PortfolioRollupResponse>(
      `/api/portfolio/rollup?view=${view}&totalCapital=${totalCapital}&includeHedges=${includeHedges}`,
    ),
  getPortfolioComparison: (view: ViewOfRisk, totalCapital: number) =>
    fetchJson<PortfolioHedgeComparisonResponse>(
      `/api/portfolio/comparison?view=${view}&totalCapital=${totalCapital}`,
    ),
  getPortfolioCompareOptions: () =>
    fetchJson<PortfolioCompareOptionsResponse>('/api/portfolio/compare/options'),
  comparePortfolios: (payload: PortfolioCompareRequest) =>
    fetchJson<PortfolioCompareResponse>('/api/portfolio/compare', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getPortfolioSnapshotInfo: (
    asOfOrOpts?:
      | string
      | null
      | {
          asOfDate?: string | null;
          plannedPortfolioId?: string | null;
          excludeContractId?: string | null;
        },
  ) => {
    const opts =
      typeof asOfOrOpts === 'string' || asOfOrOpts == null ? { asOfDate: asOfOrOpts ?? null } : asOfOrOpts;
    const query = new URLSearchParams();
    if (opts.asOfDate) query.set('asOfDate', opts.asOfDate);
    if (opts.plannedPortfolioId) query.set('plannedPortfolioId', opts.plannedPortfolioId);
    if (opts.excludeContractId) query.set('excludeContractId', opts.excludeContractId);
    const qs = query.toString();
    return fetchJson<PortfolioSnapshotInfo>(`/api/portfolio/snapshot-info${qs ? `?${qs}` : ''}`);
  },
  listBusinessPlans: () => fetchJson<BusinessPlanSummary[]>('/api/business-plans'),
  runDeterministic: (payload: {
    programmeId: string;
    view: ViewOfRisk;
    hoursClause: number;
    losses: DeterministicLossRow[];
  }) =>
    fetchJson<DeterministicRunResponse>('/api/deterministic/run', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listManifests: () => fetchJson<RunManifest[]>('/api/lineage/manifests'),
  searchAudit: (query: AuditQuery) => {
    const params = new URLSearchParams();
    params.set('group', query.group);
    if (query.programmeId) params.set('programmeId', query.programmeId);
    if (query.deal) params.set('deal', query.deal);
    if (query.layerId) params.set('layerId', query.layerId);
    if (query.eventType) params.set('eventType', query.eventType);
    if (query.name) params.set('name', query.name);
    if (query.dateFrom) params.set('dateFrom', query.dateFrom);
    if (query.dateTo) params.set('dateTo', query.dateTo);
    if (query.sort) params.set('sort', query.sort);
    if (query.direction) params.set('direction', query.direction);
    params.set('limit', String(query.limit ?? 50));
    params.set('offset', String(query.offset ?? 0));
    return fetchJson<AuditPage>(`/api/audit/events?${params.toString()}`);
  },
  checkStaleness: () => fetchJson<StaleManifestInfo[]>('/api/lineage/staleness'),
  getBenchmarks: () => fetchJson<Record<string, unknown>>('/api/benchmarks'),
};
