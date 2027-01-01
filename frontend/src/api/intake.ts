import { actorNameHeaders } from '../audit/rememberedName';
import { apiUrl, fetchJson, postJson, type ContractFull, type LossFileRecord } from './client';
import type { GraphSpec, RunManifest } from '../types/contracts';

export type IntakeDoor = 'DROP_IN' | 'EMAIL' | 'FOLDER';
export type IntakeDraftStatus = 'PENDING_REVIEW' | 'CONFIRMED' | 'DISCARDED';
export type IntakeFileKind = 'YELT' | 'ELT' | 'PDF' | 'EXCEL' | 'TEXT' | 'IMAGE';
export type FileFolderBucket = 'SUBMISSION' | 'LEGAL_CONTRACT' | 'CORRESPONDENCE' | 'PRICING';
export type ContractDocumentStage = 'DRAFT' | 'FOT' | 'FINAL';
export type ContractStageSource = 'AI' | 'HEURISTIC' | 'MANUAL';

export interface IntakeLayerDraft {
  layerCode: string;
  name: string;
  layerType: 'OCC_XL' | 'AGG_XL' | 'ILW_OPTION';
  limit: number;
  attachment: number;
  depositPremium: number;
  rol?: number | null;
  writtenLine: number;
  signedLine: number | null;
  estimatedSignedLine?: number | null;
  reinstatements: number;
  confidence: number;
}

export interface IntakeLossHistoryRow {
  year?: number | null;
  occurrenceDate?: string | null;
  eventName: string;
  groundUpLossM: number;
  currency: string;
  regionPerilKey?: string | null;
  note: string;
}

export interface IntakeExtractedData {
  cedentName: string;
  programmeName: string;
  broker: string;
  inceptionDate?: string | null;
  expiryDate?: string | null;
  treatyYear: number;
  renewalPeriod: string;
  currency: string;
  regionPerils: string[];
  perils: string[];
  layers: IntakeLayerDraft[];
  lossHistory: IntakeLossHistoryRow[];
  exposureHistory?: YearlyExposureFactor[];
  fieldConfidence: Record<string, number>;
  warnings: string[];
  rawExcerpt: string;
}

export type MatchStatus = 'EXPLICIT' | 'MATCHED' | 'AMBIGUOUS' | 'UNMATCHED';

export interface MatchCandidate {
  programmeId: string;
  label: string;
  score: number;
  reason: string;
}

export interface SubmissionDraftOut {
  draftId: string;
  door: IntakeDoor;
  status: IntakeDraftStatus;
  targetProgrammeId?: string | null;
  targetProgrammeLabel?: string | null;
  confirmedProgrammeId?: string | null;
  sourceFilename: string;
  sourceFileType: IntakeFileKind;
  sourceRef: string;
  sourceHash: string;
  simSetId?: string | null;
  simSetName?: string | null;
  lossFiles: LossFileRecord[];
  overallConfidence: number;
  extracted: IntakeExtractedData;
  graph: GraphSpec;
  createdAt: string;
  updatedAt: string;
  decidedAt?: string | null;
  /** Files that arrived together. Null on drafts stored before grouping. */
  groupId?: string | null;
  groupLabel?: string;
  /** Drafts sharing groupId, any status. 1 when groupId is null. */
  groupSize?: number;
  /** Null on a legacy row. A set targetProgrammeId then means the inbox already chose it. */
  matchStatus?: MatchStatus | null;
  /** Programmes the reviewer must choose between. Empty unless matchStatus is AMBIGUOUS. */
  matchCandidates?: MatchCandidate[];
  /** True only on an ingest, scan, or email response that returned a draft already in the queue. */
  reusedExisting?: boolean;
  /** Left out of underwriting notes when true. */
  ignoredForNotes?: boolean;
  /** Lazy folder bucket assigned on the programme. */
  folderBucket?: FileFolderBucket | null;
  /** Legal contract stage (Draft / FOT / Final) for LEGAL_CONTRACT files. */
  contractStage?: ContractDocumentStage | null;
  /** Whether contractStage came from AI, heuristic, or manual override. */
  contractStageSource?: ContractStageSource | null;
  /** Relative path materialized under programme_files/. */
  storedRelPath?: string | null;
}

export interface SubmissionConfirmRequest {
  mode?: 'CREATE_NEW' | 'ATTACH_EXISTING' | null;
  targetProgrammeId?: string | null;
  extracted?: IntakeExtractedData | null;
  graph?: GraphSpec | null;
  /** Required true before an AMBIGUOUS draft can be confirmed. */
  reviewedMatch?: boolean;
}

export interface SubmissionDraftPatch {
  targetProgrammeId?: string | null;
  simSetId?: string | null;
  extracted?: IntakeExtractedData | null;
  graph?: GraphSpec | null;
}

export interface SubmissionConfirmResponse {
  draft: SubmissionDraftOut;
  contract: ContractFull;
  action: 'CREATED_DRAFT_PROGRAMME' | 'UPDATED_PROGRAMME';
  manifest: RunManifest;
}

export interface EmailDoorStatus {
  connected: boolean;
  inboxAddress?: string | null;
  provider: string;
  message: string;
}

export interface EmailPollResult {
  connected: boolean;
  inboxAddress?: string | null;
  processedCount: number;
  skippedCount: number;
  drafts: SubmissionDraftOut[];
}

export interface WatchedProgrammeFolder {
  programmeId: string;
  cedentName: string;
  programmeName: string;
  watchedFolder: string;
  resolvedExists: boolean;
  pendingFiles: number;
}

export interface FolderDoorStatus {
  rootDir: string;
  exists: boolean;
  watchedProgrammes: WatchedProgrammeFolder[];
}

export interface FolderScanResult {
  rootDir: string;
  scannedProgrammes: number;
  pickedUpCount: number;
  skippedCount: number;
  drafts: SubmissionDraftOut[];
}

export interface IntakeStatusResponse {
  email: EmailDoorStatus;
  folder: FolderDoorStatus;
  pendingCount: number;
  maxUploadMb: number;
}

export interface PcsEventRecord {
  pcsSerial: string;
  eventName: string;
  startDate: string;
  endDate?: string | null;
  year: number;
  peril: string;
  states: string[];
  regionPerilKey?: string | null;
  industryLossM?: number | null;
  aliases: string[];
}

export interface PcsEventMatch {
  pcsSerial: string;
  eventName: string;
  eventDate: string;
  year: number;
  peril: string;
  states: string[];
  regionPerilKey?: string | null;
  industryLossM?: number | null;
  confidence: number;
  matchMethod: 'AI' | 'DETERMINISTIC' | 'MANUAL';
  rationale: string;
  confirmed: boolean;
}

export type ExposureTrendBasis = 'NONE' | 'TIV' | 'PREMIUM' | 'POLICY_COUNT' | 'COMBINED' | 'CUSTOM';

export interface YearlyExposureFactor {
  year: number;
  policyCount?: number | null;
  premiumM?: number | null;
  tivM?: number | null;
  customFactor?: number | null;
  currency?: string;
  sourceFilename?: string;
  sourceDocument?: string;
  sourcePage?: string;
  sourceSnippet?: string;
  confidence?: number;
}

export interface ExtractedClaimRow {
  occurrenceDate?: string | null;
  year?: number | null;
  amountM: number;
  currency: string;
  perilCause?: string | null;
  regionPerilKey?: string | null;
  description: string;
  claimNo?: string | null;
  status?: string | null;
  sourceDraftId?: string | null;
  sourceFilename: string;
  sourceDocument?: string;
  sourcePage?: string;
  sourceSnippet?: string;
  confidence: number;
  pcsMatch?: PcsEventMatch | null;
}

export interface DocumentClaimExtractStatus {
  draftId?: string | null;
  filename: string;
  fileType: string;
  status: 'EXTRACTED' | 'NO_CLAIMS_FOUND' | 'FAILED' | 'IGNORED' | 'SCANNING';
  claimsCount: number;
  exposureRowsCount?: number;
  error?: string | null;
  warnings: string[];
  pagesRead?: number;
  visionPagesRead?: number;
  pageCount?: number;
  readSummary?: string;
}

export interface IntakeClaimsPullResponse {
  programmeId?: string | null;
  cedentName?: string | null;
  documentsScanned: number;
  claims: ExtractedClaimRow[];
  exposureHistory?: YearlyExposureFactor[];
  documents: DocumentClaimExtractStatus[];
  errors: string[];
  state?: 'IDLE' | 'RUNNING' | 'DONE' | 'FAILED';
  completed?: number;
  total?: number;
  progress?: string;
  jobId?: string;
  providerError?: string;
}

export interface PcsMatchResponse {
  matches: (PcsEventMatch | null)[];
  provider: 'OPENAI' | 'ANTHROPIC' | 'GEMINI' | 'GROK' | 'MODAL' | 'OPENAI_COMPATIBLE' | 'DETERMINISTIC';
  catalogSize: number;
}

async function putJson<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method: 'PUT',
    headers: actorNameHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text();
    let msg = `API ${res.status}: ${text}`;
    try {
      const parsed = JSON.parse(text);
      if (typeof parsed?.detail === 'string') msg = parsed.detail;
    } catch {
      // keep raw text
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

export const intakeApi = {
  getStatus: () => fetchJson<IntakeStatusResponse>('/api/intake/status'),

  listDrafts: (params?: {
    status?: IntakeDraftStatus;
    programmeId?: string;
    door?: IntakeDoor;
    groupId?: string;
  }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.programmeId) qs.set('programmeId', params.programmeId);
    if (params?.door) qs.set('door', params.door);
    if (params?.groupId) qs.set('groupId', params.groupId);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return fetchJson<SubmissionDraftOut[]>(`/api/intake/drafts${suffix}`);
  },

  getDraft: (draftId: string) => fetchJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}`),

  uploadDropIn: async (
    file: File,
    programmeId?: string | null,
    attach?: boolean,
    loss?: {
      lossUnit?: string;
      numTrials?: number;
      eventCatalogId?: string;
      region?: string;
      peril?: string;
      vendor?: string;
      eventRateFile?: File | null;
      folderBucket?: FileFolderBucket;
      contractStage?: ContractDocumentStage;
    },
  ): Promise<SubmissionDraftOut> => {
    const fd = new FormData();
    fd.append('file', file);
    if (programmeId) fd.append('programme_id', programmeId);
    if (attach) fd.append('attach', 'true');
    if (loss?.lossUnit) fd.append('loss_unit', loss.lossUnit);
    if (loss?.numTrials && Number.isFinite(loss.numTrials)) fd.append('num_trials', String(loss.numTrials));
    if (loss?.eventCatalogId) fd.append('event_catalog_id', loss.eventCatalogId);
    if (loss?.region) fd.append('region', loss.region);
    if (loss?.peril) fd.append('peril', loss.peril);
    if (loss?.vendor) fd.append('vendor', loss.vendor);
    if (loss?.eventRateFile) fd.append('event_rate_file', loss.eventRateFile);
    if (loss?.folderBucket) fd.append('folder_bucket', loss.folderBucket);
    if (loss?.contractStage) fd.append('contract_stage', loss.contractStage);
    const res = await fetch(apiUrl('/api/intake/drop-in'), {
      method: 'POST',
      headers: actorNameHeaders(),
      body: fd,
    });
    if (!res.ok) {
      const text = await res.text();
      let msg = `Upload failed (${res.status}): ${text}`;
      try {
        const parsed = JSON.parse(text);
        if (typeof parsed?.detail === 'string') msg = parsed.detail;
      } catch {
        // keep raw text
      }
      throw new Error(msg);
    }
    return res.json() as Promise<SubmissionDraftOut>;
  },

  confirmDraft: (draftId: string, body: SubmissionConfirmRequest = {}) =>
    postJson<SubmissionConfirmResponse>(`/api/intake/drafts/${draftId}/confirm`, body),

  updateDraft: (draftId: string, patch: IntakeExtractedData | SubmissionDraftPatch) => {
    const body =
      patch !== null && typeof patch === 'object' && 'cedentName' in patch
        ? { extracted: patch }
        : patch;
    return fetchJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}`, {
      method: 'PATCH',
      headers: actorNameHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    });
  },

  discardDraft: (draftId: string) =>
    postJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}/discard`, {}),

  rereadDraft: (draftId: string) =>
    postJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}/reread`, {}),

  setFileIgnored: (draftId: string, ignored: boolean) =>
    postJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}/ignore`, { ignored }),

  setFileBucket: (
    draftId: string,
    body: { folderBucket?: FileFolderBucket | null; contractStage?: ContractDocumentStage | null },
  ) =>
    fetchJson<SubmissionDraftOut>(`/api/intake/drafts/${draftId}/bucket`, {
      method: 'PATCH',
      headers: actorNameHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    }),

  setWatchedFolder: (programmeId: string, watchedFolder: string | null) =>
    putJson<ContractFull>(`/api/intake/programmes/${programmeId}/watched-folder`, { watchedFolder }),

  scanFolders: (programmeId?: string) =>
    postJson<FolderScanResult>(
      programmeId ? `/api/intake/folder/scan?programmeId=${encodeURIComponent(programmeId)}` : '/api/intake/folder/scan',
      {},
    ),

  pullClaims: (params: { programmeId?: string; cedentName?: string; draftIds?: string[] }) =>
    postJson<IntakeClaimsPullResponse>('/api/intake/claims/pull', params),

  claimsPullStatus: (programmeId: string) =>
    fetchJson<IntakeClaimsPullResponse>(
      `/api/intake/claims/pull?programmeId=${encodeURIComponent(programmeId)}`,
    ),

  claimsJobStatus: (jobId: string) =>
    fetchJson<IntakeClaimsPullResponse>(
      `/api/intake/claims/pull?jobId=${encodeURIComponent(jobId)}`,
    ),

  extractClaimsFile: async (file: File, programmeId?: string | null): Promise<IntakeClaimsPullResponse> => {
    const fd = new FormData();
    fd.append('file', file);
    if (programmeId) fd.append('programme_id', programmeId);
    const res = await fetch(apiUrl('/api/intake/claims/extract'), {
      method: 'POST',
      headers: actorNameHeaders(),
      body: fd,
    });
    if (!res.ok) {
      const text = await res.text();
      let msg = `Claims extraction failed (${res.status}): ${text}`;
      try {
        const parsed = JSON.parse(text);
        if (typeof parsed?.detail === 'string') msg = parsed.detail;
      } catch {
        // keep raw text
      }
      throw new Error(msg);
    }
    return res.json() as Promise<IntakeClaimsPullResponse>;
  },

  listPcsEvents: async (params?: { year?: number; peril?: string; q?: string }): Promise<PcsEventRecord[]> => {
    const qs = new URLSearchParams();
    if (params?.year != null) qs.set('year', String(params.year));
    if (params?.peril) qs.set('peril', params.peril);
    if (params?.q) qs.set('q', params.q);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    const data = await fetchJson<{ events?: PcsEventRecord[] } | PcsEventRecord[]>(`/api/pcs/events${suffix}`);
    if (Array.isArray(data)) return data;
    return Array.isArray(data?.events) ? data.events : [];
  },

  matchPcsEvents: (
    rows: Array<{
      occurrenceDate?: string | null;
      year?: number | null;
      description: string;
      perilCause?: string | null;
      regionPerilKey?: string | null;
      amountM?: number | null;
    }>,
    useAi = true,
  ) => postJson<PcsMatchResponse>('/api/pcs/match', { rows, useAi }),
};
